"""Evidence-linked root-cause investigation helpers.

Outputs ranked hypotheses, never an unsupported declaration of causality.
"""
from __future__ import annotations

from collections import Counter, defaultdict
from datetime import datetime
from typing import Any


def _time_key(event: dict[str, Any]) -> str:
    return str(event.get("occurred_at") or "")


def investigate_issue(finding: dict[str, Any], events: list[dict[str, Any]],\n                      prior_context: dict[str, Any] | None = None) -> dict[str, Any]:
    component = str(finding.get("component") or "")
    symptom = str(finding.get("symptom") or "")
    relevant = [e for e in events if e.get("component") == component]
    hypotheses: list[dict[str, Any]] = []

    if "error" in symptom or component.startswith("system_health"):
        by_trace: dict[str, list[dict[str, Any]]] = defaultdict(list)
        failing_trace_ids = {
            str(event.get("trace_id")) for event in relevant
            if event.get("trace_id")
            and str(event.get("status", "")).lower() in {"error", "failed"}
        }
        for event in events:
            trace_id = event.get("trace_id")
            if trace_id and str(trace_id) in failing_trace_ids:
                by_trace[str(trace_id)].append(event)
        failing_components = Counter()
        trace_examples = []
        for trace_id, chain in by_trace.items():
            chain.sort(key=_time_key)
            errors = [e for e in chain if str(e.get("status", "")).lower() in {"error", "failed"}]
            if not errors:
                continue
            first_error = errors[0]
            failing_components[str(first_error.get("component") or "unknown")] += 1
            before = [e for e in chain if _time_key(e) < _time_key(first_error)]
            trace_examples.append({
                "trace_id": trace_id,
                "first_observed_error": {
                    "component": first_error.get("component"),
                    "operation": first_error.get("operation"),
                    "occurred_at": first_error.get("occurred_at"),
                    "error": first_error.get("error"),
                },
                "immediately_preceding_stage": (
                    {"component": before[-1].get("component"),
                     "operation": before[-1].get("operation"),
                     "status": before[-1].get("status")} if before else None
                ),
            })
        if failing_components:
            stage, count = failing_components.most_common(1)[0]
            hypotheses.append({
                "candidate": f"First observed failure is concentrated in {stage}",
                "evidence_count": count,
                "supporting_traces": trace_examples[:5],
                "confidence": "correlation_only_not_proven_cause",
                "next_verification": "Inspect the first failing operation and its immediate upstream inputs.",
            })
        else:
            hypotheses.append({
                "candidate": "No correlated trace IDs were available to reconstruct the failure chain",
                "evidence_count": len(relevant),
                "confidence": "insufficient_trace_linkage",
                "next_verification": "Collect trace_id, timestamp and upstream stage events for the failing operation.",
            })

    if symptom == "low_recent_win_rate":
        outcomes = [
            e for e in events if e.get("component") == "outcome.verification"
            and (e.get("outputs") or {}).get("result") in {"WIN", "LOSS"}
        ]
        groups: dict[str, list[str]] = defaultdict(list)
        for event in outcomes:
            symbol = str(event.get("symbol") or "UNKNOWN")
            groups[symbol].append(event["outputs"]["result"])
        by_asset = []
        for symbol, results in groups.items():
            n = len(results)
            if n >= 5:
                by_asset.append({
                    "symbol": symbol, "decisive_outcomes": n,
                    "win_rate_percent": round(results.count("WIN") / n * 100, 2),
                })
        by_asset.sort(key=lambda x: x["win_rate_percent"])
        hypotheses.append({
            "candidate": "Performance may be concentrated in particular assets",
            "asset_samples": by_asset[:10],
            "confidence": "descriptive_comparison_only",
            "next_verification": "Check asset sample sizes, market regimes and out-of-sample stability before changing strategy.",
        })

    if not hypotheses:
        hypotheses.append({
            "candidate": "Evidence is not yet sufficient to isolate a likely failing function",
            "confidence": "insufficient_evidence",
            "next_verification": "Continue observation and collect more linked events before proposing a change.",
        })

    return {
        "issue_component": component,
        "symptom": symptom,
        "event_window_count": len(events),
        "component_event_count": len(relevant),
        "hypotheses": hypotheses,
        "historical_context": prior_context or {},\n        "historical_context_is_not_causal_evidence": True,\n        "causal_status": "NOT_PROVEN",
        "must_not_be_used_as_automatic_patch_instruction": True,
    }
