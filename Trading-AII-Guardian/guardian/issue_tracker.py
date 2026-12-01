"""Evidence-first issue fingerprints and lifecycle helpers."""
from __future__ import annotations

import hashlib
import json
from typing import Any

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
