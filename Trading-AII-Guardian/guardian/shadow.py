"""Deterministic paired shadow-decision comparison.

This module compares two already-produced decision streams on the same frozen
historical/replay cases. It does NOT execute arbitrary proposal code or call
the live trading bot. A replay adapter must produce candidate decisions in an
isolated process before these records are evaluated.
"""
from __future__ import annotations

import hashlib
import json
from typing import Any

VALID_DECISIONS = {"BUY", "SELL", "NO_TRADE"}
VALID_OUTCOMES = {"WIN", "LOSS", "DRAW"}


def canonical_dataset_fingerprint(cases: list[dict[str, Any]]) -> str:
    """Hash normalized paired cases; ordering of input rows does not matter."""
    normalized = []
    for row in cases:
        normalized.append({
            "case_id": str(row.get("case_id") or ""),
            "baseline_decision": str(row.get("baseline_decision") or "").upper(),
            "candidate_decision": str(row.get("candidate_decision") or "").upper(),
            "outcome": str(row.get("outcome") or "").upper(),
        })
    normalized.sort(key=lambda item: item["case_id"])
    payload = json.dumps(normalized, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _decision_metrics(rows: list[dict[str, Any]], key: str) -> dict[str, Any]:
    traded = [row for row in rows if row[key] in {"BUY", "SELL"}]
    correct = sum(
        1 for row in traded
        if row["outcome"] == "DRAW"
        or (row[key] == "BUY" and row["outcome"] == "WIN")
        or (row[key] == "SELL" and row["outcome"] == "LOSS")
    )
    decisive = [row for row in traded if row["outcome"] in {"WIN", "LOSS"}]
    decisive_correct = sum(
        1 for row in decisive
        if (row[key] == "BUY" and row["outcome"] == "WIN")
        or (row[key] == "SELL" and row["outcome"] == "LOSS")
    )
    return {
        "signals": len(traded),
        "coverage_percent": round(len(traded) / len(rows) * 100, 2) if rows else 0.0,
        "decisive_samples": len(decisive),
        "decisive_accuracy_percent": round(decisive_correct / len(decisive) * 100, 2)
        if decisive else None,
        "draw_count": sum(1 for row in traded if row["outcome"] == "DRAW"),
    }


def compare_shadow_decisions(
    cases: list[dict[str, Any]], *, proposal_id: str,
    approval_status: str, source_commit: str,
    expected_dataset_fingerprint: str | None = None,
    min_cases: int = 20,
) -> dict[str, Any]:
    """Compare baseline/candidate on paired cases, requiring explicit approval."""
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
        outcome = str(raw.get("outcome") or "").upper()
        if not case_id or len(case_id) > 160 or case_id in seen:
            raise ValueError("case_id must be non-empty, bounded and unique")
        if baseline not in VALID_DECISIONS or candidate not in VALID_DECISIONS:
            raise ValueError("decisions must be BUY, SELL or NO_TRADE")
        if outcome not in VALID_OUTCOMES:
            raise ValueError("outcome must be WIN, LOSS or DRAW")
        seen.add(case_id)
        cleaned.append({
            "case_id": case_id, "baseline_decision": baseline,
            "candidate_decision": candidate, "outcome": outcome,
        })

    cleaned.sort(key=lambda row: row["case_id"])
    fingerprint = canonical_dataset_fingerprint(cleaned)
    if expected_dataset_fingerprint and fingerprint != expected_dataset_fingerprint:
        raise ValueError("dataset fingerprint mismatch; refusing comparison")

    baseline = _decision_metrics(cleaned, "baseline_decision")
    candidate = _decision_metrics(cleaned, "candidate_decision")
    disagreements = [
        row for row in cleaned
        if row["baseline_decision"] != row["candidate_decision"]
    ]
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
            "A replay adapter must prove both decisions used identical point-in-time inputs.",
            "Historical paired results do not establish future profitability.",
            "NO_TRADE decisions affect coverage, not directional accuracy.",
            "No live orders, broker calls, source-database writes or strategy changes occur.",
        ],
    }
