"""Bounded, append-only learning history for Guardian issue audits.

Historical decisions and hypotheses are context, never proof of causality.
Only allow-listed, bounded metadata is stored.
"""
from __future__ import annotations

from typing import Any
from psycopg.types.json import Jsonb
from .audit_store import _connect

_ALLOWED_KINDS = {"issue_observed", "diagnosis_recorded", "proposal_decision", "validation_result", "issue_status"}
_ALLOWED_FIELDS = {
    "component", "symptom", "severity", "status", "latest_event_at",
    "code_version", "source_path", "function", "hypothesis_count",
    "confidence_band", "hypothesis_summary", "proposal_id", "decision",
    "validation_status", "sample_count", "fold_count", "note_code",
    "market_symbol", "market_side", "timeframe", "accuracy_percent",
    "majority_baseline_accuracy_percent", "brier_score", "log_loss",
}


def _safe_metadata(metadata: dict[str, Any] | None) -> dict[str, Any]:
    source = metadata if isinstance(metadata, dict) else {}
    safe: dict[str, Any] = {}
    for key in _ALLOWED_FIELDS:
        value = source.get(key)
        if value is None:
            continue
        if isinstance(value, bool):
            safe[key] = value
        elif isinstance(value, (int, float)):
            safe[key] = value
        elif isinstance(value, str):
            safe[key] = value[:240]
    return safe


def record_memory_event(*, issue_id: str, fingerprint: str, event_kind: str,
                        event_key: str, metadata: dict[str, Any] | None = None) -> bool:
    """Append one idempotent memory event; returns False for an existing event key."""
    if event_kind not in _ALLOWED_KINDS:
        raise ValueError("unsupported Guardian memory event kind")
    if not issue_id.startswith("guardian-") or len(issue_id) > 80:
        raise ValueError("invalid issue id")
    if not event_key or len(event_key) > 200:
        raise ValueError("invalid event key")
    safe = _safe_metadata(metadata)
    with _connect() as conn:
        row = conn.execute(
            """INSERT INTO guardian_audit_memory
               (issue_id, fingerprint, event_kind, event_key, metadata)
               VALUES (%s,%s,%s,%s,%s)
               ON CONFLICT (event_key) DO NOTHING
               RETURNING memory_id""",
            (issue_id, fingerprint, event_kind, event_key, Jsonb(safe)),
        ).fetchone()
    return row is not None


def recent_memory(issue_id: str, limit: int = 20) -> list[dict[str, Any]]:
    if not 1 <= limit <= 100:
        raise ValueError("limit must be between 1 and 100")
    with _connect() as conn:
        rows = conn.execute(
            """SELECT event_kind, metadata, created_at
               FROM guardian_audit_memory WHERE issue_id=%s
               ORDER BY created_at DESC, memory_id DESC LIMIT %s""",
            (issue_id, limit),
        ).fetchall()
    return [
        {"event_kind": row[0], "metadata": row[1] or {}, "created_at": row[2]}
        for row in rows
    ]


def learning_context(issue_id: str, limit: int = 30) -> dict[str, Any]:
    """Return a compact, allow-listed summary of this fingerprint's prior history."""
    history = recent_memory(issue_id, limit=limit)
    diagnoses, decisions, validations = [], [], []
    for item in history:
        kind, meta = item["event_kind"], item["metadata"]
        if kind == "diagnosis_recorded":
            diagnoses.append({
                "hypothesis_summary": meta.get("hypothesis_summary", ""),
                "confidence_band": meta.get("confidence_band", ""),
                "created_at": item["created_at"],
            })
        elif kind == "proposal_decision":
            decisions.append({
                "decision": meta.get("decision", ""),
                "proposal_id": meta.get("proposal_id", ""),
                "created_at": item["created_at"],
            })
        elif kind == "validation_result":
            validations.append({
                "validation_status": meta.get("validation_status", ""),
                "market_symbol": meta.get("market_symbol", ""),
                "market_side": meta.get("market_side", ""),
                "timeframe": meta.get("timeframe", ""),
                "sample_count": meta.get("sample_count"),
                "fold_count": meta.get("fold_count"),
                "accuracy_percent": meta.get("accuracy_percent"),
                "majority_baseline_accuracy_percent": meta.get("majority_baseline_accuracy_percent"),
                "brier_score": meta.get("brier_score"),
                "log_loss": meta.get("log_loss"),
                "created_at": item["created_at"],
            })
    return {
        "prior_occurrence_count": sum(x["event_kind"] == "issue_observed" for x in history),
        "prior_diagnoses": diagnoses[:5],
        "prior_decisions": decisions[:5],
        "prior_validations": validations[:5],
        "interpretation": "Historical context only; repeated symptoms and prior hypotheses do not prove the current root cause.",
    }


def similar_issue_memory(fingerprint: str, exclude_issue_id: str, limit: int = 5) -> list[dict[str, Any]]:
    """Find other issue histories by exact fingerprint; deterministic issue IDs usually keep one issue history."""
    if not 1 <= limit <= 20:
        raise ValueError("limit must be between 1 and 20")
    with _connect() as conn:
        rows = conn.execute(
            """SELECT issue_id, event_kind, metadata, created_at
               FROM guardian_audit_memory
               WHERE fingerprint=%s AND issue_id<>%s
               ORDER BY created_at DESC LIMIT %s""",
            (fingerprint, exclude_issue_id, limit),
        ).fetchall()
    return [
        {"issue_id": r[0], "event_kind": r[1], "metadata": r[2] or {}, "created_at": r[3]}
        for r in rows
    ]
