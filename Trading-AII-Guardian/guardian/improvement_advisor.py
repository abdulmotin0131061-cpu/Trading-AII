"""Evidence-gated improvement advisor; creates plans, never edits live code."""
from __future__ import annotations

from typing import Any


def build_improvement_proposal(issue: dict[str, Any], issue_id: str,
                              investigation: dict[str, Any] | None = None) -> dict[str, Any] | None:
    evidence = issue.get("evidence") or {}
    component = str(issue.get("component") or "")
    symptom = str(issue.get("symptom") or "")
    severity = str(issue.get("severity") or "warning").lower()

    if symptom == "low_recent_win_rate":
        if int(evidence.get("verified_decisive_outcomes", 0)) < 10:
            return None
        title = "Validate weak recent performance before changing strategy"
        action = (
            "Do not change live thresholds yet. Segment verified outcomes by asset, "
            "direction, entry time and market condition; collect real payout/net-P&L data; "
            "run chronological walk-forward validation before proposing strategy changes."
        )
        risk = "low"
        reason = "The observed win rate is descriptive and does not identify a causal strategy defect."
    elif symptom == "repeated_trace_errors":
        count = int(evidence.get("error_count_in_window", 0))
        if count < 3:
            return None
        title = f"Investigate repeated failures in {component}"
        action = (
            "Inspect the first failing operation and upstream inputs. If evidence confirms "
            "transient provider/network failures, prototype bounded retry/backoff and "
            "rate-limit handling in an isolated branch; do not alter live signal decisions."
        )
        risk = "medium"
        reason = f"{count} errors were observed in the monitoring window; causal mechanism is not proven."
    elif symptom == "incomplete_calculation_trace":
        title = "Close missing calculation-audit coverage"
        action = (
            "Add explicit bounded trace events at the missing calculation stage, including "
            "inputs, parameters, intermediate values, output, and each early-return reason."
        )
        risk = "low"
        reason = "Incomplete evidence directly prevents reliable diagnosis."
    elif symptom == "incomplete_calculation_trace" or component == "trace_coverage":
        title = "Complete missing calculation trace evidence"
        action = (
            "Identify the specific calculation functions and branches that are not fully traced. "
            "Add bounded intermediate-value and early-return trace events, then verify coverage "
            "with static inventory and runtime trace tests."
        )
        risk = "low"
        reason = "The audit directly observed incomplete calculation evidence; this limits reliable diagnosis."
    elif component.startswith("system_health."):
        title = f"Restore and verify {component.removeprefix('system_health.')}"
        action = (
            "Reproduce the health failure with read-only checks, verify the upstream service "
            "and data freshness, then test a recovery change in isolation before considering release."
        )
        risk = "medium"
        reason = "The health check observed a degraded component; root cause still needs confirmation."
    else:
        return None

    return {
        "issue_id": issue_id,
        "title": title,
        "rationale": reason,
        "proposed_action": action,
        "risk_level": risk,
        "evidence": evidence,
        "investigation": investigation or {},
        "validation_plan": [
            "Review the proposed change and source-code diff in an isolated branch",
            "Run unit and integration tests; failed tests block progression",
            "Run chronological out-of-sample/walk-forward evaluation where applicable",
            "Run shadow comparison against the unchanged live signal engine",
            "Run paper trading with a minimum sample and compare against baseline",
            "Present results, limitations and rollback plan for explicit human approval",
        ],
        "safety": {
            "live_code_modified": False,
            "live_strategy_modified": False,
            "trades_executed": False,
            "approval_required_before_testing": True,
            "testing_approval_is_not_live_release_approval": True,
        },
        "status": "draft",
    }
