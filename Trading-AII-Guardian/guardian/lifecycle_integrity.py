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


def reconcile_outcome_integrity(trades: list[dict[str, Any]],
                                events: list[dict[str, Any]],
                                processing_timeout_minutes: int = 10) -> list[dict[str, Any]]:
    """Conservative outcome-state audit; missing traces are unverifiable, not failures."""
    from datetime import datetime, timezone, timedelta

    by_trade: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for event in events:
        trade_id = (event.get("inputs") or {}).get("trade_id")
        if trade_id is not None:
            by_trade[str(trade_id)].append(event)

    findings = []
    now = datetime.now(timezone.utc)
    valid_results = {"WIN", "LOSS", "DRAW", "UNAVAILABLE"}
    for trade in trades:
        trade_id = trade.get("trade_id", trade.get("id"))
        if trade_id is None:
            continue
        status = str(trade.get("status") or "").upper()
        result = str(trade.get("result") or "").upper()
        updated_at = trade.get("updated_at")
        if isinstance(updated_at, str):
            try:
                updated_at = datetime.fromisoformat(updated_at.replace("Z", "+00:00"))
            except ValueError:
                updated_at = None
        if isinstance(updated_at, datetime) and updated_at.tzinfo is None:
            updated_at = updated_at.replace(tzinfo=timezone.utc)

        if status == "RESULT_PROCESSING" and isinstance(updated_at, datetime):
            if now - updated_at > timedelta(minutes=max(1, int(processing_timeout_minutes))):
                findings.append({
                    "component": "outcome.recovery",
                    "symptom": "result_processing_stale",
                    "title": "Trade is stuck in RESULT_PROCESSING beyond the recovery threshold",
                    "severity": "warning", "symbol": str(trade_id),
                    "evidence": {"trade_id": str(trade_id), "status": status,
                                 "updated_at": updated_at.isoformat(),
                                 "timeout_minutes": processing_timeout_minutes,
                                 "classification": "stale_processing_candidate"},
                })

        if status == "COMPLETED" and result not in {"WIN", "LOSS", "DRAW"}:
            findings.append({
                "component": "outcome.integrity",
                "symptom": "completed_trade_invalid_result",
                "title": "Completed trade has a missing or invalid decisive result",
                "severity": "critical", "symbol": str(trade_id),
                "evidence": {"trade_id": str(trade_id), "status": status,
                             "result": result or None,
                             "classification": "confirmed_persisted_state_mismatch"},
            })
            continue

        if status == "COMPLETED":
            related = by_trade.get(str(trade_id), [])
            outcome_events = [
                event for event in related
                if event.get("component") == "outcome.transaction"
                and event.get("operation") == "persist_outcome_and_learning"
                and (event.get("inputs") or {}).get("result") == result
                and (event.get("outputs") or {}).get("source_transaction_committed") is True
            ]
            if not outcome_events:
                # Older deployments, queue overflow, or missing correlation make
                # this unverifiable. Do not assert that learning failed.
                findings.append({
                    "component": "outcome.integrity",
                    "symptom": "completed_outcome_without_commit_trace",
                    "title": "Completed result has no matching Guardian commit trace",
                    "severity": "info", "symbol": str(trade_id),
                    "evidence": {"trade_id": str(trade_id), "result": result,
                                 "classification": "unverifiable",
                                 "legacy_or_missing_trace_id": not bool(trade.get("guardian_trace_id")),
                                 "source_status": status},
                })
    return findings
