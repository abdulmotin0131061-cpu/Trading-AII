"""Read-only reconciliation of persisted trade flags and Telegram delivery traces."""
from __future__ import annotations
from collections import defaultdict
from typing import Any


def reconcile_trade_lifecycle(trades: list[dict[str, Any]],
                              events: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Return evidence-backed discrepancies; missing history is never called failure."""
    by_trade: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for event in events:
        if event.get("component") != "notification.telegram":
            continue
        trade_id = (event.get("inputs") or {}).get("trade_id")
        if trade_id is not None:
            by_trade[str(trade_id)].append(event)

    findings = []
    for trade in trades:
        trade_id = trade.get("trade_id", trade.get("id"))
        if trade_id is None:
            continue
        related = by_trade.get(str(trade_id), [])
        for stage, flag, message_types in (
            ("entry", "msg_sent", {"entry", "entry_retry"}),
            ("result", "result_sent", {"result", "result_retry"}),
        ):
            accepted = [
                e for e in related
                if e.get("operation") == "telegram_delivery_accepted"
                and (e.get("inputs") or {}).get("message_type") in message_types
                and (e.get("outputs") or {}).get("provider_accepted") is True
            ]
            if accepted and trade.get(flag) is False:
                findings.append({
                    "component": "trade.lifecycle",
                    "symptom": f"{stage}_provider_accepted_flag_false",
                    "title": f"{stage.title()} Telegram accepted but persisted DB flag is false",
                    "severity": "warning", "symbol": str(trade_id),
                    "evidence": {
                        "trade_id": str(trade_id), "stage": stage,
                        "provider_acceptance_event_count": len(accepted),
                        "persisted_flag": False,
                        "classification": "confirmed_state_mismatch",
                        "latest_event_at": max(
                            (e.get("occurred_at") for e in accepted if e.get("occurred_at")),
                            default=None),
                        "source_status": str(trade.get("status", "")),
                    },
                })
            elif trade.get(flag) is True and not accepted:
                # Legacy records, queue loss, or pre-instrumentation paths are
                # indistinguishable from a missing event: explicitly unverifiable.
                findings.append({
                    "component": "trade.lifecycle",
                    "symptom": f"{stage}_flag_without_correlated_acceptance_trace",
                    "title": f"{stage.title()} sent flag has no verifiable Guardian acceptance trace",
                    "severity": "info", "symbol": str(trade_id),
                    "evidence": {
                        "trade_id": str(trade_id), "stage": stage,
                        "persisted_flag": True, "classification": "unverifiable",
                        "legacy_or_missing_trace_id": not bool(trade.get("guardian_trace_id")),
                        "source_status": str(trade.get("status", "")),
                    },
                })
    return findings
