"""Deterministic paired shadow-decision comparison.

Compares supplied baseline/candidate decisions against independent market
direction labels. It never imports or executes the live trading bot.
"""
from __future__ import annotations

import hashlib
import json
from typing import Any

VALID_DECISIONS = {"BUY", "SELL", "NO_TRADE"}
VALID_MARKET_DIRECTIONS = {"UP", "DOWN", "FLAT"}


def canonical_dataset_fingerprint(cases: list[dict[str, Any]]) -> str:
    normalized = [{
        "case_id": str(row.get("case_id") or ""),
        "baseline_decision": str(row.get("baseline_decision") or "").upper(),
        "candidate_decision": str(row.get("candidate_decision") or "").upper(),
        "market_direction": str(row.get("market_direction") or "").upper(),
    } for row in cases]
    normalized.sort(key=lambda item: item["case_id"])
    payload = json.dumps(normalized, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _decision_metrics(rows: list[dict[str, Any]], key: str) -> dict[str, Any]:
    traded = [row for row in rows if row[key] in {"BUY", "SELL"}]
    decisive = [row for row in traded if row["market_direction"] in {"UP", "DOWN"}]
    correct = sum(
        1 for row in decisive
        if (row[key] == "BUY" and row["market_direction"] == "UP")
        or (row[key] == "SELL" and row["market_direction"] == "DOWN")
    )
    return {
        "signals": len(traded),
        "coverage_percent": round(len(traded) / len(rows) * 100, 2) if rows else 0.0,
        "decisive_samples": len(decisive),
        "decisive_accuracy_percent": round(correct / len(decisive) * 100, 2)
        if decisive else None,
        "flat_count": sum(1 for row in traded if row["market_direction"] == "FLAT"),
    }


def compare_shadow_decisions(
    cases: list[dict[str, Any]], *, proposal_id: str,
    approval_status: str, source_commit: str,
    expected_dataset_fingerprint: str | None = None,
    min_cases: int = 20,
) -> dict[str, Any]:
    if approval_status != "approved_for_testing":
        raise PermissionError("proposal must be approved_for_testing")
    if not proposal_id or len(proposal_id) > 128:
        raise ValueError("a valid proposal_id is required")
    if not source_commit or len(source_commit) > 64:
        raise ValueError("source_commit is required to bind the baseline version")
    if min_cases < 1:
        raise ValueError("min_cases must be positive")

    seen: set[str] = set()
    cleaned: list[dict[str, Any]] = []
    for raw in cases:
        if not isinstance(raw, dict):
            raise ValueError("each case must be an object")
        case_id = str(raw.get("case_id") or "")
        baseline = str(raw.get("baseline_decision") or "").upper()
        candidate = str(raw.get("candidate_decision") or "").upper()
        direction = str(raw.get("market_direction") or "").upper()
        if not case_id or len(case_id) > 160 or case_id in seen:
            raise ValueError("case_id must be non-empty, bounded and unique")
        if baseline not in VALID_DECISIONS or candidate not in VALID_DECISIONS:
            raise ValueError("decisions must be BUY, SELL or NO_TRADE")
        if direction not in VALID_MARKET_DIRECTIONS:
            raise ValueError("market_direction must be UP, DOWN or FLAT")
        seen.add(case_id)
        cleaned.append({
            "case_id": case_id, "baseline_decision": baseline,
            "candidate_decision": candidate, "market_direction": direction,
        })

    cleaned.sort(key=lambda row: row["case_id"])
    fingerprint = canonical_dataset_fingerprint(cleaned)
    if expected_dataset_fingerprint and fingerprint != expected_dataset_fingerprint:
        raise ValueError("dataset fingerprint mismatch; refusing comparison")

    baseline = _decision_metrics(cleaned, "baseline_decision")
    candidate = _decision_metrics(cleaned, "candidate_decision")
    disagreements = [row for row in cleaned
                     if row["baseline_decision"] != row["candidate_decision"]]
    status = "COMPLETED" if len(cleaned) >= min_cases else "INSUFFICIENT_DATA"
    return {
        "status": status,
        "comparison_type": "PAIRED_SHADOW_DECISION_REPLAY",
        "proposal_id": proposal_id,
        "source_commit": source_commit,
        "dataset_fingerprint": fingerprint,
        "case_count": len(cleaned),
        "minimum_cases": min_cases,
        "baseline": baseline,
        "candidate": candidate,
        "decision_disagreement_count": len(disagreements),
        "decision_disagreement_percent": round(len(disagreements) / len(cleaned) * 100, 2)
        if cleaned else 0.0,
        "candidate_minus_baseline_decisive_accuracy_pp": (
            round(candidate["decisive_accuracy_percent"] -
                  baseline["decisive_accuracy_percent"], 2)
            if candidate["decisive_accuracy_percent"] is not None
            and baseline["decisive_accuracy_percent"] is not None else None
        ),
        "limitations": [
            "Compares supplied decisions; it does not execute or validate proposal source code.",
            "Market direction must be independently derived from timestamp-aligned prices.",
            "A baseline WIN/LOSS label is not valid ground truth for a candidate decision.",
            "Historical paired results do not establish future profitability.",
            "NO_TRADE decisions affect coverage, not directional accuracy.",
            "No live orders, broker calls, source-database writes or strategy changes occur.",
        ],
    }


def run_paired_candle_strategy_comparison(
    candles: list[dict[str, Any]], *,
    baseline_evaluator: Any, candidate_evaluator: Any,
    proposal_id: str, approval_status: str, source_commit: str,
    baseline_version: str, candidate_version: str,
    symbol: str, timeframe: str,
    warmup_candles: int = 50, max_cases: int = 5000,
    neutral_threshold_bps: float = 0.0, min_cases: int = 20,
) -> dict[str, Any]:
    """Run both reviewed evaluators on identical point-in-time candle history.

    Each decision sees only candles closed up to its decision timestamp.
    The next candle's close is used solely as independent outcome evidence.
    Evaluator functions must be reviewed/pure; this is not a sandbox.
    """
    from guardian.replay import normalize_candles, replay_paired_decisions
    from guardian.market_truth import classify_market_direction

    normalized = normalize_candles(candles)
    replay = replay_paired_decisions(
        normalized,
        baseline_evaluator=baseline_evaluator,
        candidate_evaluator=candidate_evaluator,
        baseline_version=baseline_version,
        candidate_version=candidate_version,
        proposal_id=proposal_id,
        approval_status=approval_status,
        symbol=symbol,
        timeframe=timeframe,
        warmup_candles=warmup_candles,
        max_cases=max_cases,
    )
    # replay starts at warmup index; paired item i maps to candle i+warmup.
    scored = []
    for offset, pair in enumerate(replay["cases"]):
        next_index = warmup_candles + offset
        entry = float(normalized[next_index - 1]["close"])
        exit_price = float(normalized[next_index]["close"])
        direction = classify_market_direction(
            entry, exit_price, neutral_threshold_bps=neutral_threshold_bps
        )
        scored.append({
            "case_id": pair["case_id"],
            "baseline_decision": pair["baseline_decision"],
            "candidate_decision": pair["candidate_decision"],
            "market_direction": direction,
        })
    comparison = compare_shadow_decisions(
        scored, proposal_id=proposal_id, approval_status=approval_status,
        source_commit=source_commit, min_cases=min_cases,
    )
    comparison["comparison_type"] = "PAIRED_POINT_IN_TIME_CANDLE_STRATEGY_COMPARISON"
    comparison["replay"] = {
        "dataset_fingerprint": replay["dataset_fingerprint"],
        "paired_decision_fingerprint": replay["paired_decision_fingerprint"],
        "baseline_version": replay["baseline_version"],
        "candidate_version": replay["candidate_version"],
        "warmup_candle_count": replay["warmup_candle_count"],
        "paired_case_count": replay["paired_case_count"],
        "safety": replay["safety"],
    }
    comparison["outcome_horizon"] = "NEXT_CANDLE_CLOSE_TO_CLOSE"
    comparison["neutral_threshold_bps"] = neutral_threshold_bps
    comparison["limitations"].extend([
        "Outcome horizon is one candle close-to-close, not broker expiry settlement.",
        "Evaluators are injected reviewed callables and must be side-effect free.",
        "This wrapper does not prove either evaluator is equivalent to original main.py.",
    ])
    return comparison
