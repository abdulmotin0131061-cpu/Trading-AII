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
                    "confidence": "evidence-backed pattern; root cause not yet proven",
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
