"""Conservative evidence-based diagnostics; no unsupported AI certainty."""
from __future__ import annotations
from collections import Counter
from typing import Any


def analyze_recent_events(events: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Return explainable candidate issues from actual trace events only."""
    issues = []
    errors = [e for e in events if str(e.get("status", "")).lower() in {"error", "failed"}]
    if errors:
        counts = Counter(str(e.get("component", "unknown")) for e in errors)
        for component, count in counts.most_common(5):
            samples = [e for e in errors if str(e.get("component", "unknown")) == component][:3]
            issues.append({
                "component": component,
                "symptom": "repeated_trace_errors",
                "title": f"Trace errors detected in {component}",
                "severity": "critical" if count >= 5 else "warning",
                "evidence": {
                    "error_count_in_window": count,
                    "sample_operations": [e.get("operation") for e in samples],
                    "sample_errors": [e.get("error") for e in samples],
                    "window_event_count": len(events),
                    "latest_event_at": max((str(e.get("occurred_at")) for e in samples if e.get("occurred_at")), default=""),
                    "confidence": "evidence-backed pattern; root cause not yet proven",
                },
            })
    outcomes = [
        e.get("outputs", {}).get("result")
        for e in events
        if e.get("component") == "outcome.verification"
        and e.get("outputs", {}).get("result") in {"WIN", "LOSS", "DRAW"}
    ]
    decisive = [x for x in outcomes if x in {"WIN", "LOSS"}]
    if len(decisive) >= 10:
        wins = decisive.count("WIN")
        win_rate = wins / len(decisive) * 100.0
        if win_rate < 40.0:
            issues.append({
                "component": "strategy.performance",
                "symptom": "low_recent_win_rate",
                "title": "Recent verified win rate is below the monitoring threshold",
                "severity": "warning",
                "evidence": {
                    "verified_decisive_outcomes": len(decisive),
                    "wins": wins,
                    "losses": decisive.count("LOSS"),
                    "win_rate_percent": round(win_rate, 2),
                    "minimum_sample": 10,
                    "threshold_percent": 40.0,
                    "latest_event_at": max((str(e.get("occurred_at")) for e in events
                                            if e.get("component") == "outcome.verification"
                                            and e.get("occurred_at")), default=""),
                    "confidence": "descriptive recent sample only; not proof of root cause",
                },
            })

    incomplete = [
        e for e in events
        if (e.get("metadata") or {}).get("trace_completeness") == "INCOMPLETE"
        or (e.get("data_quality") or {}).get("trace_completeness") == "INCOMPLETE"
    ]
    if incomplete:
        issues.append({
            "component": "trace_coverage",
            "symptom": "incomplete_calculation_trace",
            "title": "Some calculation traces are incomplete",
            "severity": "warning",
            "evidence": {
                "incomplete_event_count": len(incomplete),
                "sample_components": [e.get("component") for e in incomplete[:10]],
                "latest_event_at": max((str(e.get("occurred_at")) for e in incomplete if e.get("occurred_at")), default=""),
                "confidence": "directly observed missing/truncated evidence",
            },
        })
    return issues


def format_diagnosis(issue: dict[str, Any]) -> str:
    evidence = issue.get("evidence") or {}
    return (
        f"Guardian finding: {issue.get('title')}\n"
        f"Severity: {issue.get('severity')}\n"
        f"Observed evidence: {evidence}\n"
        "Root cause: not confirmed; investigate the listed component before changing code."
    )
