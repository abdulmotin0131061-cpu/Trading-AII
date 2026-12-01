"""Evidence-first issue fingerprints and lifecycle helpers."""
from __future__ import annotations

import hashlib
import json
from typing import Any
from datetime import datetime, timezone

from .audit_store import upsert_issue, update_issue_status


def issue_fingerprint(component: str, symptom: str, symbol: str | None = None) -> str:
    raw = "|".join((component.strip().lower(), symptom.strip().lower(), (symbol or "").strip().upper()))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:24]


def record_issue(
    *, component: str, symptom: str, title: str, severity: str,
    symbol: str | None = None, evidence: dict[str, Any] | None = None,
) -> str:
    fingerprint = issue_fingerprint(component, symptom, symbol)
    issue_id = f"guardian-{fingerprint}"
    safe_evidence = evidence or {}
    # Ensure evidence is JSON serializable before it reaches the database.
    json.dumps(safe_evidence, default=str)
    upsert_issue(
        issue_id=issue_id, fingerprint=fingerprint, title=title,
        severity=severity, evidence=safe_evidence,
    )
    return issue_id


def set_issue_status(issue_id: str, status: str, note: str | None = None) -> None:
    update_issue_status(issue_id, status, note)



def has_new_evidence_since_user_action(issue: dict[str, Any]) -> bool:
    """True only when the newest observed evidence is later than the last user/system decision."""
    evidence = issue.get("evidence") or {}
    latest_raw = evidence.get("latest_event_at")
    decisions = issue.get("user_decisions") or []
    if not latest_raw or not decisions:
        return False
    latest_decision = decisions[-1]
    decision_raw = latest_decision.get("at") if isinstance(latest_decision, dict) else None
    if not decision_raw:
        return False
    try:
        latest = datetime.fromisoformat(str(latest_raw).replace("Z", "+00:00"))
        decided = datetime.fromisoformat(str(decision_raw).replace("Z", "+00:00"))
        if latest.tzinfo is None:
            latest = latest.replace(tzinfo=timezone.utc)
        if decided.tzinfo is None:
            decided = decided.replace(tzinfo=timezone.utc)
        return latest > decided
    except (TypeError, ValueError):
        return False
