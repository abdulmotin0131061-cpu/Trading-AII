"""Offline end-to-end Guardian strategy pipeline replay.

Composes the existing pure feature, historical-evidence, ML and decision
primitives for a sequence of immutable point-in-time snapshots. It does not
fetch source data, execute main.py, place trades or run candidate code.
"""
from __future__ import annotations

from datetime import datetime
import hashlib
import json
import math
from typing import Any, Mapping, Sequence

from guardian.decision_engine import DecisionConfig, evaluate_final_decision
from guardian.strategy_replay import (
    FEATURE_NAMES,
    build_setup_features_from_snapshot,
    predict_logistic_model,
    replay_historical_evidence,
    train_ml_point_in_time,
)


def _aware_time(value: Any) -> datetime:
    if isinstance(value, datetime):
        parsed = value
    elif isinstance(value, str):
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    else:
        raise ValueError("decision_time must be timezone-aware")
    if parsed.tzinfo is None:
        raise ValueError("decision_time must be timezone-aware")
    return parsed


def _safe_case(case: Mapping[str, Any], index: int) -> dict[str, Any]:
    if not isinstance(case, Mapping):
        raise ValueError(f"case {index} must be a mapping")
    required = ("decision_time", "symbol", "side", "timeframe",
                "close", "indicator_snapshot", "historical_candidates", "training_rows")
    missing = [key for key in required if key not in case]
    if missing:
        raise ValueError(f"case {index} missing required fields: {', '.join(missing)}")
    when = _aware_time(case["decision_time"])
    side = str(case["side"]).upper()
    if side not in {"BUY", "SELL"}:
        raise ValueError("side must be BUY or SELL")
    if not str(case["symbol"]).strip() or not str(case["timeframe"]).strip():
        raise ValueError("symbol and timeframe are required")
    return {
        "decision_time": when,
        "symbol": str(case["symbol"]),
        "side": side,
        "timeframe": str(case["timeframe"]),
        "close": case["close"],
        "high": case.get("high"),
        "low": case.get("low"),
        "volume": case.get("volume"),
        "indicator_snapshot": case["indicator_snapshot"],
        "historical_candidates": case["historical_candidates"],
        "training_rows": case["training_rows"],
        "decision_config": case.get("decision_config"),
    }


def replay_guardian_strategy(
    cases: Sequence[Mapping[str, Any]],
    *,
    proposal_id: str,
    approval_status: str,
    baseline_version: str,
    guardian_version: str,
    distance_threshold: float = 0.42,
    historical_top_n: int = 500,
    historical_half_life_days: float = 30.0,
    historical_minimum_samples: int = 20,
    historical_strong_sample_minimum: float = 100.0,
    ml_minimum_samples: int = 50,
    ml_l2: float = 0.01,
    ml_learning_rate: float = 0.1,
    ml_iterations: int = 300,
    minimum_ml_prediction_samples: int = 50,
    max_cases: int = 5000,
) -> dict[str, Any]:
    """Run a complete Guardian-side decision pipeline on caller-supplied snapshots.

    Each case must contain only candles closed at decision_time and source
    historical/training rows available strictly before that time. The function
    enforces strict time and market filters in the downstream replay routines.
    Approval is mandatory even though the replay is offline and read-only.
    """
    if approval_status != "approved_for_testing":
        raise PermissionError("proposal must be approved_for_testing")
    if not proposal_id or not baseline_version or not guardian_version:
        raise ValueError("proposal and both version pins are required")
    if not cases:
        raise ValueError("at least one replay case is required")
    if len(cases) > max_cases:
        raise ValueError("replay exceeds max_cases")
    if max_cases < 1:
        raise ValueError("max_cases must be positive")

    outputs = []
    for index, raw_case in enumerate(cases):
        case = _safe_case(raw_case, index)
        decision_time = case["decision_time"]
        feature_result = build_setup_features_from_snapshot(
            case["close"], case["indicator_snapshot"],
            high=case["high"], low=case["low"], volume=case["volume"],
        )
        features = feature_result["features"]
        indicator_confidence = case["indicator_snapshot"].get("confidence", 0.0)

        historical = replay_historical_evidence(
            features, case["historical_candidates"],
            symbol=case["symbol"], side=case["side"],
            timeframe=case["timeframe"], decision_time=decision_time,
            distance_threshold=distance_threshold, top_n=historical_top_n,
            half_life_days=historical_half_life_days,
            minimum_samples=historical_minimum_samples,
            strong_sample_minimum=historical_strong_sample_minimum,
        )
        model = train_ml_point_in_time(
            case["training_rows"], symbol=case["symbol"], side=case["side"],
            timeframe=case["timeframe"], decision_time=decision_time,
            feature_names=FEATURE_NAMES, minimum_samples=ml_minimum_samples,
            l2=ml_l2, learning_rate=ml_learning_rate, iterations=ml_iterations,
        )
        prediction = predict_logistic_model(
            model if model.get("status") == "TRAINED" else None,
            features, minimum_samples=minimum_ml_prediction_samples,
        )
        config = case["decision_config"] or DecisionConfig()
        final = evaluate_final_decision(
            case["side"], indicator_confidence, historical, prediction, config,
        )
        outputs.append({
            "case_index": index,
            "case_id": f"{case['symbol']}:{case['timeframe']}:{decision_time.isoformat()}",
            "decision_time": decision_time.isoformat(),
            "symbol": case["symbol"], "side": case["side"],
            "timeframe": case["timeframe"],
            "feature_stage": feature_result,
            "historical_stage": historical,
            "ml_training_stage": model,
            "ml_prediction_stage": prediction,
            "final_decision_stage": final,
            "audit": {
                "historical_strict_before_cutoff": historical["audit"]["lookahead_prevention"],
                "ml_strict_before_cutoff": model["point_in_time_audit"]["strict_before_cutoff_enforced"],
                "training_rows_market_scoped": True,
                "decision_is_reproducible_from_supplied_snapshot": True,
            },
        })

    canonical = json.dumps(outputs, sort_keys=True, separators=(",", ":"), default=str)
    return {
        "status": "COMPLETED",
        "replay_type": "GUARDIAN_END_TO_END_POINT_IN_TIME_PIPELINE",
        "proposal_id": proposal_id,
        "baseline_version": baseline_version,
        "guardian_version": guardian_version,
        "case_count": len(outputs),
        "result_fingerprint": hashlib.sha256(canonical.encode("utf-8")).hexdigest(),
        "decisions": outputs,
        "safety": {
            "approval_checked": True,
            "source_bot_imported": False,
            "source_database_written": False,
            "market_api_called": False,
            "telegram_called": False,
            "broker_order_sent": False,
            "live_strategy_modified": False,
        },
        "limitations": [
            "This composes Guardian primitives; it does not execute the original main.py pipeline.",
            "Indicator snapshots must be independently generated and source-parity validated.",
            "Historical candidates and training rows must be a sanitized point-in-time snapshot.",
            "The ML stage is refit per case; source model-cache and retraining-cooldown parity are not modeled.",
            "No next-candle settlement, payout economics or baseline-versus-candidate comparison is inferred.",
            "A completed replay is not evidence of profitability or production equivalence.",
        ],
    }
