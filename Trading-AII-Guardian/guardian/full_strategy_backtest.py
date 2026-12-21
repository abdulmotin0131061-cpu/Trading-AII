"""Chronological, outcome-scored full Guardian strategy backtest.

This composes the Guardian point-in-time decision pipeline with independently
supplied next-observation prices. It never fetches data or executes the source
bot, proposal code, broker orders, or network calls.
"""
from __future__ import annotations

from datetime import datetime
import hashlib
import json
import math
from typing import Any, Mapping, Sequence

from guardian.economics import summarize_trade_economics
from guardian.market_truth import classify_market_direction
from guardian.strategy_pipeline_replay import replay_guardian_strategy


def _time(value: Any, field: str) -> datetime:
    if isinstance(value, datetime):
        parsed = value
    elif isinstance(value, str):
        try:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            raise ValueError(f"{field} must be an ISO timestamp") from None
    else:
        raise ValueError(f"{field} must be a timezone-aware timestamp")
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ValueError(f"{field} must be timezone-aware")
    return parsed


def _positive_price(value: Any, field: str) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        raise ValueError(f"{field} must be finite and positive") from None
    if not math.isfinite(number) or number <= 0:
        raise ValueError(f"{field} must be finite and positive")
    return number


def run_full_strategy_backtest(
    cases: Sequence[Mapping[str, Any]], *,
    proposal_id: str, approval_status: str,
    baseline_version: str, guardian_version: str,
    neutral_threshold_bps: float = 0.0,
    starting_equity: float = 1000.0,
    **pipeline_options: Any,
) -> dict[str, Any]:
    """Replay decisions, then score them against later independent prices.

    Each case includes the strategy snapshot fields required by
    replay_guardian_strategy plus entry_price, exit_price and outcome_time.
    Optional stake/payout_rate/fee/slippage_bps are used only when every
    traded case supplies explicit stake and payout terms.
    """
    if approval_status != "approved_for_testing":
        raise PermissionError("proposal must be approved_for_testing")
    if not cases:
        raise ValueError("at least one backtest case is required")
    try:
        threshold = float(neutral_threshold_bps)
    except (TypeError, ValueError, OverflowError):
        raise ValueError("neutral_threshold_bps must be finite and non-negative") from None
    if not math.isfinite(threshold) or threshold < 0:
        raise ValueError("neutral_threshold_bps must be finite and non-negative")

    prepared: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    previous_time: datetime | None = None
    for index, raw in enumerate(cases):
        if not isinstance(raw, Mapping):
            raise ValueError(f"case {index} must be a mapping")
        required = ("decision_time", "outcome_time", "entry_price", "exit_price")
        missing = [name for name in required if name not in raw]
        if missing:
            raise ValueError(f"case {index} missing outcome fields: {', '.join(missing)}")
        decision_time = _time(raw["decision_time"], "decision_time")
        outcome_time = _time(raw["outcome_time"], "outcome_time")
        if outcome_time <= decision_time:
            raise ValueError("outcome_time must be strictly after decision_time")
        if previous_time is not None and decision_time <= previous_time:
            raise ValueError("cases must be strictly chronological with unique decision times")
        previous_time = decision_time
        case_id = str(raw.get("case_id") or (
            f"{raw.get('symbol', '')}:{raw.get('timeframe', '')}:{decision_time.isoformat()}"
        ))
        if not case_id or case_id in seen_ids:
            raise ValueError("case_id must be non-empty and unique")
        seen_ids.add(case_id)
        prepared.append({
            "raw": raw, "case_id": case_id, "decision_time": decision_time,
            "outcome_time": outcome_time,
            "entry_price": _positive_price(raw["entry_price"], "entry_price"),
            "exit_price": _positive_price(raw["exit_price"], "exit_price"),
        })

    pipeline_cases = []
    for item in prepared:
        pipeline_cases.append({key: value for key, value in item["raw"].items()
                               if key not in {"case_id", "outcome_time", "entry_price",
                                              "exit_price", "stake", "payout_rate",
                                              "fee", "slippage_bps"}})
    replay = replay_guardian_strategy(
        pipeline_cases, proposal_id=proposal_id,
        approval_status=approval_status, baseline_version=baseline_version,
        guardian_version=guardian_version, **pipeline_options,
    )

    scored: list[dict[str, Any]] = []
    economics_rows: list[dict[str, Any]] = []
    missing_economic_terms = 0
    for item, decision_case in zip(prepared, replay["decisions"]):
        raw = item["raw"]
        market_direction = classify_market_direction(
            item["entry_price"], item["exit_price"],
            neutral_threshold_bps=threshold,
        )
        decision = decision_case["final_decision_stage"]["decision"]
        if decision == "NO_TRADE":
            outcome = "NO_TRADE"
        elif market_direction == "FLAT":
            outcome = "DRAW"
        else:
            correct = ((decision == "BUY" and market_direction == "UP")
                       or (decision == "SELL" and market_direction == "DOWN"))
            outcome = "WIN" if correct else "LOSS"
        scored.append({
            "case_id": item["case_id"],
            "decision_time": item["decision_time"].isoformat(),
            "outcome_time": item["outcome_time"].isoformat(),
            "symbol": decision_case["symbol"], "side": decision_case["side"],
            "decision": decision,
            "combined_confidence": decision_case["final_decision_stage"]["combined_confidence"],
            "market_direction": market_direction, "outcome": outcome,
            "entry_price": item["entry_price"], "exit_price": item["exit_price"],
            "market_movement_bps": (item["exit_price"] - item["entry_price"])
                                   / item["entry_price"] * 10000.0,
        })
        if decision != "NO_TRADE":
            if "stake" in raw and "payout_rate" in raw:
                economics_rows.append({
                    "result": outcome, "stake": raw["stake"],
                    "payout_rate": raw["payout_rate"],
                    "fee": raw.get("fee", 0.0),
                    "slippage_bps": raw.get("slippage_bps", 0.0),
                })
            else:
                missing_economic_terms += 1

    traded = [row for row in scored if row["decision"] in {"BUY", "SELL"}]
    decisive = [row for row in traded if row["outcome"] in {"WIN", "LOSS"}]
    wins = sum(row["outcome"] == "WIN" for row in decisive)
    losses = sum(row["outcome"] == "LOSS" for row in decisive)
    draws = sum(row["outcome"] == "DRAW" for row in traded)
    no_trade = len(scored) - len(traded)
    economics = None
    economics_status = "INSUFFICIENT_EXPLICIT_ECONOMIC_DATA"
    if traded and missing_economic_terms == 0 and len(economics_rows) == len(traded):
        economics = summarize_trade_economics(economics_rows, starting_equity=starting_equity)
        economics_status = "ESTIMATED_FROM_EXPLICIT_TERMS"

    payload = {"pipeline_fingerprint": replay["result_fingerprint"],
               "scored_cases": scored, "neutral_threshold_bps": threshold}
    fingerprint = hashlib.sha256(json.dumps(
        payload, sort_keys=True, separators=(",", ":"), default=str
    ).encode("utf-8")).hexdigest()
    return {
        "status": "COMPLETED",
        "backtest_type": "FULL_GUARDIAN_PIPELINE_WITH_INDEPENDENT_FORWARD_OUTCOMES",
        "proposal_id": proposal_id, "baseline_version": baseline_version,
        "guardian_version": guardian_version, "case_count": len(scored),
        "dataset_fingerprint": fingerprint,
        "pipeline_fingerprint": replay["result_fingerprint"],
        "metrics": {
            "signals": len(traded), "no_trade": no_trade,
            "coverage_percent": len(traded) / len(scored) * 100.0,
            "wins": wins, "losses": losses, "draws": draws,
            "decisive_trades": len(decisive),
            "win_rate_percent": wins / len(decisive) * 100.0 if decisive else None,
            "loss_rate_percent": losses / len(decisive) * 100.0 if decisive else None,
            "market_flat_percent": draws / len(traded) * 100.0 if traded else None,
        },
        "economics": economics, "economics_status": economics_status,
        "missing_economic_terms": missing_economic_terms, "cases": scored,
        "safety": {
            "approval_checked": True, "source_bot_imported": False,
            "source_database_written": False, "market_api_called": False,
            "telegram_called": False, "broker_order_sent": False,
            "live_strategy_modified": False,
        },
        "limitations": [
            "This runs the Guardian-side pipeline, not the original main.py runtime.",
            "Indicator snapshots, history and training rows must be source-validated, point-in-time snapshots.",
            "Forward prices must come from an independent, timestamp-aligned source; provenance is not verified here.",
            "A single next-price comparison is not an expiry/settlement or broker-result emulator.",
            "Economic metrics are withheld unless every signal has explicit stake and payout terms.",
            "Backtest results do not establish future profitability or authorize live release.",
        ],
    }
