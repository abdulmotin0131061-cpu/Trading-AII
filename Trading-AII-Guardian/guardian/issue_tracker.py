"""Evidence-first issue fingerprints and lifecycle helpers."""
from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone, timedelta
from typing import Any

from .audit_store import upsert_issue, update_issue_status
from .memory import record_memory_event


def issue_fingerprint(component: str, symptom: str, symbol: str | None = None) -> str:
    raw = "|".join((component.strip().lower(), symptom.strip().lower(), (symbol or "").strip().upper()))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:24]


def record_issue(*, component: str, symptom: str, title: str, severity: str,
                 symbol: str | None = None, evidence: dict[str, Any] | None = None) -> str:
    fingerprint = issue_fingerprint(component, symptom, symbol)
    issue_id = f"guardian-{fingerprint}"
    safe_evidence = evidence or {}
    json.dumps(safe_evidence, default=str)
    upsert_issue(issue_id=issue_id, fingerprint=fingerprint, title=title,
                 severity=severity, evidence=safe_evidence)
    latest = safe_evidence.get("latest_event_at")
    event_key = f"observed:{issue_id}:{latest or datetime.now(timezone.utc).date().isoformat()}"
    record_memory_event(
        issue_id=issue_id, fingerprint=fingerprint, event_kind="issue_observed",
        event_key=event_key,
        metadata={
            "component": component, "symptom": symptom, "severity": severity,
            "status": "observed", "latest_event_at": latest,
            "code_version": safe_evidence.get("code_version"),
            "source_path": safe_evidence.get("source_path"),
        },
    )
    return issue_id


def set_issue_status(issue_id: str, status: str, note: str | None = None) -> None:
    update_issue_status(issue_id, status, note)


def _parse_timestamp(value: Any) -> datetime | None:
    if not value:
        return None
    try:
        parsed = value if isinstance(value, datetime) else datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed.astimezone(timezone.utc)
    except (TypeError, ValueError):
        return None


def has_new_evidence_since_user_action(issue: dict[str, Any]) -> bool:
    evidence = issue.get("evidence") or {}
    latest = _parse_timestamp(evidence.get("latest_event_at"))
    decisions = issue.get("user_decisions") or []
    if not latest or not decisions:
        return False
    decision = decisions[-1]
    decided = _parse_timestamp(decision.get("at") if isinstance(decision, dict) else None)
    return bool(decided and latest > decided)


def should_time_escalate_ignored_issue(issue: dict[str, Any], *, now: datetime | None = None,
                                      escalation_after_hours: int = 24) -> bool:
    """Escalate an actively recurring ignored issue after a quiet period."""
    if str(issue.get("status", "")).lower() != "ignored":
        return False
    if not 1 <= escalation_after_hours <= 168:
        raise ValueError("escalation_after_hours must be between 1 and 168")
    decisions = issue.get("user_decisions") or []
    if not decisions or not isinstance(decisions[-1], dict):
        return False
    decision_at = _parse_timestamp(decisions[-1].get("at"))
    current = _parse_timestamp(now or datetime.now(timezone.utc))
    return bool(decision_at and current and current >= decision_at + timedelta(hours=escalation_after_hours))
