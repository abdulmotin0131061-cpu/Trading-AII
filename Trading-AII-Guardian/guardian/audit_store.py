"""Persistent PostgreSQL audit storage owned by Guardian.

This module connects only to GUARDIAN_DATABASE_URL. It must never be pointed at
the live Trading-AII database. All SQL values are parameterized.
"""
from __future__ import annotations

import json
import logging
from datetime import datetime
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import psycopg
from psycopg.types.json import Jsonb

from .config import settings

logger = logging.getLogger("trading_aii_guardian.audit_store")
_SCHEMA = Path(__file__).with_name("schema.sql")


def _connect():
    if not settings.audit_database_url:
        raise RuntimeError("GUARDIAN_DATABASE_URL is not configured")
    return psycopg.connect(settings.audit_database_url, connect_timeout=8)


def initialize_database() -> None:
    """Create Guardian tables in its own database; never call on the source DB."""
    sql = _SCHEMA.read_text(encoding="utf-8")
    with _connect() as conn:
        # Execute statements individually for psycopg3 compatibility.
        for statement in sql.split(";"):
            statement = statement.strip()
            if statement:
                conn.execute(statement)


def save_trace_event(payload: dict[str, Any]) -> None:
    """Persist a complete event payload plus indexed fields."""
    occurred_at = payload.get("occurred_at")
    if isinstance(occurred_at, str):
        occurred_at = datetime.fromisoformat(occurred_at.replace("Z", "+00:00"))
    with _connect() as conn:
        conn.execute(
            """
            INSERT INTO guardian_trace_events
              (event_id, trace_id, parent_event_id, occurred_at, event_type,
               component, operation, symbol, timeframe, code_version, status,
               duration_ms, payload)
            VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
            ON CONFLICT (event_id) DO NOTHING
            """,
            (
                payload["event_id"], payload["trace_id"], payload.get("parent_event_id"),
                occurred_at, payload["event_type"], payload["component"],
                payload["operation"], payload.get("symbol"), payload.get("timeframe"),
                payload.get("code_version"), payload.get("status", "unknown"),
                payload.get("duration_ms"), Jsonb(payload),
            ),
        )


def upsert_issue(
    *, issue_id: str, fingerprint: str, title: str, severity: str,
    status: str = "open", evidence: dict[str, Any] | None = None,
) -> None:
    """Create or refresh a deduplicated issue while retaining acknowledgement."""
    with _connect() as conn:
        conn.execute(
            """
            INSERT INTO guardian_issues
              (issue_id, fingerprint, title, severity, status, evidence)
            VALUES (%s,%s,%s,%s,%s,%s)
            ON CONFLICT (issue_id) DO UPDATE SET
              fingerprint=EXCLUDED.fingerprint,
              title=EXCLUDED.title,
              severity=EXCLUDED.severity,
              last_seen_at=NOW(),
              evidence=guardian_issues.evidence || EXCLUDED.evidence,
              status=CASE
                WHEN guardian_issues.status='resolved'
                 AND NULLIF(EXCLUDED.evidence->>'latest_event_at', '') IS NOT NULL
                 AND (EXCLUDED.evidence->>'latest_event_at')::timestamptz
                     > COALESCE(guardian_issues.resolved_at, '-infinity'::timestamptz)
                THEN 'open'
                WHEN guardian_issues.status='user_reported_fixed'
                 AND NULLIF(EXCLUDED.evidence->>'latest_event_at', '') IS NOT NULL
                 AND (EXCLUDED.evidence->>'latest_event_at')::timestamptz
                     > COALESCE(guardian_issues.user_reported_fixed_at, '-infinity'::timestamptz)
                THEN 'open'
                ELSE guardian_issues.status
              END,
              resolved_at=CASE
                WHEN guardian_issues.status='resolved'
                 AND NULLIF(EXCLUDED.evidence->>'latest_event_at', '') IS NOT NULL
                 AND (EXCLUDED.evidence->>'latest_event_at')::timestamptz
                     > COALESCE(guardian_issues.resolved_at, '-infinity'::timestamptz)
                THEN NULL
                ELSE guardian_issues.resolved_at
              END,
              user_reported_fixed_at=CASE
                WHEN guardian_issues.status='user_reported_fixed'
                 AND NULLIF(EXCLUDED.evidence->>'latest_event_at', '') IS NOT NULL
                 AND (EXCLUDED.evidence->>'latest_event_at')::timestamptz
                     > COALESCE(guardian_issues.user_reported_fixed_at, '-infinity'::timestamptz)
                THEN NULL
                ELSE guardian_issues.user_reported_fixed_at
              END
            """,
            (issue_id, fingerprint, title, severity, status, Jsonb(evidence or {})),
        )


def update_issue_status(issue_id: str, status: str, note: str | None = None) -> None:
    allowed = {"open", "investigating", "acknowledged", "user_reported_fixed", "resolved", "ignored"}
    if status not in allowed:
        raise ValueError(f"Unsupported issue status: {status}")
    with _connect() as conn:
        conn.execute(
            """
            UPDATE guardian_issues
            SET status=%s,
                acknowledged_at=CASE WHEN %s='acknowledged' THEN NOW()
                                     ELSE acknowledged_at END,
                user_reported_fixed_at=CASE WHEN %s='user_reported_fixed' THEN NOW()
                                            ELSE user_reported_fixed_at END,
                resolved_at=CASE WHEN %s='resolved' THEN NOW()
                                 WHEN %s<>'resolved' THEN NULL
                                 ELSE resolved_at END,
                user_decisions=user_decisions || jsonb_build_array(
                    jsonb_build_object('at', NOW(), 'status', %s::text, 'note', %s::text)),
                last_seen_at=NOW()
            WHERE issue_id=%s
            """,
            (status, status, status, status, status, status, note, issue_id),
        )


def recent_issues(limit: int = 50) -> list[dict[str, Any]]:
    if not 1 <= limit <= 500:
        raise ValueError("limit must be between 1 and 500")
    with _connect() as conn:
        rows = conn.execute(
            """SELECT issue_id, fingerprint, title, severity, status,
                      first_seen_at, last_seen_at, acknowledged_at, resolved_at, evidence
               FROM guardian_issues ORDER BY last_seen_at DESC LIMIT %s""",
            (limit,),
        ).fetchall()
    keys = ("issue_id", "fingerprint", "title", "severity", "status",
            "first_seen_at", "last_seen_at", "acknowledged_at", "resolved_at", "evidence")
    return [dict(zip(keys, row)) for row in rows]



def claim_issue_notification(issue_id: str, cooldown_hours: int = 6) -> bool:
    """Atomically allow at most one notification per issue per cooldown window."""
    if not 1 <= cooldown_hours <= 168:
        raise ValueError("cooldown_hours must be between 1 and 168")
    with _connect() as conn:
        row = conn.execute(
            """
            INSERT INTO guardian_notification_log(issue_id, last_sent_at)
            VALUES (%s, NOW())
            ON CONFLICT (issue_id) DO UPDATE
              SET last_sent_at=NOW()
              WHERE guardian_notification_log.last_sent_at
                    < NOW() - (%s * INTERVAL '1 hour')
            RETURNING issue_id
            """,
            (issue_id, cooldown_hours),
        ).fetchone()
    return row is not None


def release_issue_notification(issue_id: str) -> None:
    """Allow retry when Telegram delivery failed."""
    with _connect() as conn:
        conn.execute("DELETE FROM guardian_notification_log WHERE issue_id=%s", (issue_id,))


def latest_code_snapshot(repository: str, git_ref: str) -> dict[str, Any] | None:
    """Return latest snapshot for a repository/ref from Guardian's own DB."""
    with _connect() as conn:
        row = conn.execute(
            """SELECT commit_sha, file_manifest, detected_at
               FROM guardian_code_snapshots
               WHERE repository=%s AND git_ref=%s
               ORDER BY detected_at DESC, snapshot_id DESC LIMIT 1""",
            (repository, git_ref),
        ).fetchone()
    if not row:
        return None
    return {"commit_sha": row[0], "file_manifest": row[1], "detected_at": row[2]}


def save_code_snapshot(repository: str, git_ref: str, commit_sha: str,
                       file_manifest: dict[str, str]) -> None:
    """Persist a successful complete source snapshot."""
    with _connect() as conn:
        conn.execute(
            """INSERT INTO guardian_code_snapshots(repository, git_ref, commit_sha, file_manifest)
               VALUES (%s, %s, %s, %s)""",
            (repository, git_ref, commit_sha, Jsonb(file_manifest)),
        )


def get_issue(issue_id: str) -> dict[str, Any] | None:
    with _connect() as conn:
        row = conn.execute(
            """SELECT issue_id, title, severity, status, evidence, user_decisions,
                      first_seen_at, last_seen_at, resolved_at
               FROM guardian_issues WHERE issue_id=%s""",
            (issue_id,),
        ).fetchone()
    if not row:
        return None
    keys = ("issue_id", "title", "severity", "status", "evidence", "user_decisions",
            "first_seen_at", "last_seen_at", "resolved_at")
    return dict(zip(keys, row))


def get_runtime_state(state_key: str, default: str = "0") -> str:
    with _connect() as conn:
        row = conn.execute(
            "SELECT state_value FROM guardian_runtime_state WHERE state_key=%s",
            (state_key,),
        ).fetchone()
    return row[0] if row else default


def set_runtime_state(state_key: str, state_value: str) -> None:
    with _connect() as conn:
        conn.execute(
            """INSERT INTO guardian_runtime_state(state_key, state_value)
               VALUES (%s, %s)
               ON CONFLICT(state_key) DO UPDATE
                 SET state_value=EXCLUDED.state_value, updated_at=NOW()""",
            (state_key, state_value),
        )


def record_issue_system_escalation(issue_id: str, note: str) -> None:
    """Advance the evidence baseline after a justified repeat alert."""
    with _connect() as conn:
        conn.execute(
            """UPDATE guardian_issues
               SET user_decisions=user_decisions || jsonb_build_array(
                   jsonb_build_object('at', NOW(), 'status', 'system_escalated', 'note', %s)),
                   last_seen_at=NOW()
               WHERE issue_id=%s""",
            (note, issue_id),
        )


def last_sent_daily_report_day():
    with _connect() as conn:
        row = conn.execute(
            "SELECT MAX(report_date) FROM guardian_daily_reports WHERE telegram_sent_at IS NOT NULL"
        ).fetchone()
    return row[0] if row else None


def mark_daily_report_sent(report_day: str) -> None:
    with _connect() as conn:
        conn.execute(
            """UPDATE guardian_daily_reports
               SET telegram_sent_at=NOW(), delivery_attempts=delivery_attempts+1
               WHERE report_date=%s""",
            (report_day,),
        )


def save_validation_run(symbol: str, side: str, timeframe: str,
                        report: dict[str, Any]) -> None:
    with _connect() as conn:
        conn.execute(
            """INSERT INTO guardian_validation_runs
               (symbol, side, timeframe, proposal_id, source_commit_sha,
                dataset_sha256, reproducible, report)
               VALUES (%s, %s, %s, %s, %s, %s, %s, %s)""",
            (symbol, side, timeframe, report.get("proposal_id"),
             (report.get("source_version") or {}).get("commit_sha"),
             report.get("dataset_sha256"), report.get("reproducible"),
             Jsonb(report)),
        )



def create_improvement_proposal(proposal: dict[str, Any]) -> str | None:
    """Reuse prior proposals; create a new one only after materially newer evidence."""
    issue_id = str(proposal["issue_id"])
    latest_raw = (proposal.get("evidence") or {}).get("latest_event_at")
    latest_at = None
    if latest_raw:
        try:
            latest_at = datetime.fromisoformat(str(latest_raw).replace("Z", "+00:00"))
        except ValueError:
            latest_at = None
    with _connect() as conn:
        existing = conn.execute(
            """SELECT proposal_id, status, created_at
               FROM guardian_improvement_proposals
               WHERE issue_id=%s ORDER BY created_at DESC LIMIT 1""",
            (issue_id,),
        ).fetchone()
        if existing:
            proposal_id_existing, existing_status, created_at = existing
            if existing_status in {"draft", "approved_for_testing", "testing"}:
                return proposal_id_existing
            if latest_at is None or latest_at <= created_at:
                return None
        proposal_id = "guardian-proposal-" + uuid4().hex[:12]
        conn.execute(
            """INSERT INTO guardian_improvement_proposals
               (proposal_id, issue_id, title, rationale, proposed_action, risk_level,
                validation_plan, evidence, status)
               VALUES (%s,%s,%s,%s,%s,%s,%s,%s,'draft')""",
            (proposal_id, issue_id, proposal["title"], proposal["rationale"],
             proposal["proposed_action"], proposal["risk_level"],
             Jsonb(proposal["validation_plan"]),
             Jsonb({"evidence": proposal.get("evidence", {}),
                    "investigation": proposal.get("investigation", {}),
                    "safety": proposal.get("safety", {})})),
        )
    return proposal_id


def get_improvement_proposal(proposal_id: str) -> dict[str, Any] | None:
    with _connect() as conn:
        row = conn.execute(
            """SELECT proposal_id, issue_id, title, rationale, proposed_action,
                      risk_level, validation_plan, evidence, status, user_decisions,
                      created_at, updated_at
               FROM guardian_improvement_proposals WHERE proposal_id=%s""",
            (proposal_id,),
        ).fetchone()
    if not row:
        return None
    keys = ("proposal_id", "issue_id", "title", "rationale", "proposed_action",
            "risk_level", "validation_plan", "evidence", "status", "user_decisions",
            "created_at", "updated_at")
    return dict(zip(keys, row))


def recent_improvement_proposals(limit: int = 20) -> list[dict[str, Any]]:
    if not 1 <= limit <= 100:
        raise ValueError("limit must be between 1 and 100")
    with _connect() as conn:
        rows = conn.execute(
            """SELECT proposal_id, issue_id, title, risk_level, status, created_at
               FROM guardian_improvement_proposals
               ORDER BY updated_at DESC LIMIT %s""",
            (limit,),
        ).fetchall()
    keys = ("proposal_id", "issue_id", "title", "risk_level", "status", "created_at")
    return [dict(zip(keys, row)) for row in rows]


def update_improvement_proposal_status(proposal_id: str, status: str,
                                       note: str | None = None) -> None:
    transitions = {
        "draft": {"approved_for_testing", "rejected"},
        "approved_for_testing": {"testing", "rejected"},
        "testing": {"passed", "failed"},
        "passed": {"rejected"},
        "failed": {"draft", "rejected"},
        "rejected": set(),
    }
    with _connect() as conn:
        row = conn.execute(
            "SELECT status FROM guardian_improvement_proposals WHERE proposal_id=%s FOR UPDATE",
            (proposal_id,),
        ).fetchone()
        if not row:
            raise KeyError("Improvement proposal not found")
        current = row[0]
        if status not in transitions.get(current, set()):
            raise ValueError(f"Invalid proposal transition: {current} -> {status}")
        conn.execute(
            """UPDATE guardian_improvement_proposals
               SET status=%s, updated_at=NOW(),
                   user_decisions=user_decisions || jsonb_build_array(
                     jsonb_build_object('at', NOW(), 'status', %s::text, 'note', %s::text))
               WHERE proposal_id=%s""",
            (status, status, note, proposal_id),
        )


def latest_purpose_inventory(repository: str, git_ref: str,
                             source_path: str) -> dict[str, Any] | None:
    with _connect() as conn:
        row = conn.execute(
            """SELECT commit_sha, inventory, created_at, updated_at
               FROM guardian_purpose_inventories
               WHERE repository=%s AND git_ref=%s AND source_path=%s
               ORDER BY updated_at DESC LIMIT 1""",
            (repository, git_ref, source_path),
        ).fetchone()
    if not row:
        return None
    return dict(zip(("commit_sha", "inventory", "created_at", "updated_at"), row))


def save_purpose_inventory(repository: str, git_ref: str, source_path: str,
                            commit_sha: str, inventory: dict[str, Any]) -> None:
    with _connect() as conn:
        conn.execute(
            """INSERT INTO guardian_purpose_inventories
               (repository, git_ref, source_path, commit_sha, inventory)
               VALUES (%s, %s, %s, %s, %s)
               ON CONFLICT(repository, git_ref, source_path, commit_sha)
               DO UPDATE SET inventory=EXCLUDED.inventory, updated_at=NOW()""",
            (repository, git_ref, source_path, commit_sha, Jsonb(inventory)),
        )


def recent_purpose_inventories(limit: int = 20) -> list[dict[str, Any]]:
    if not 1 <= limit <= 100:
        raise ValueError("limit must be between 1 and 100")
    with _connect() as conn:
        rows = conn.execute(
            """SELECT repository, git_ref, source_path, commit_sha, inventory, updated_at
               FROM (
                 SELECT DISTINCT ON (repository, git_ref, source_path)
                        repository, git_ref, source_path, commit_sha, inventory, updated_at
                 FROM guardian_purpose_inventories
                 ORDER BY repository, git_ref, source_path, updated_at DESC
               ) latest
               ORDER BY updated_at DESC LIMIT %s""",
            (limit,),
        ).fetchall()
    keys = ("repository", "git_ref", "source_path", "commit_sha", "inventory", "updated_at")
    return [dict(zip(keys, row)) for row in rows]


def get_trace_event_page(trace_id: str, page: int = 1,
                         page_size: int = 2) -> tuple[int, list[dict[str, Any]]]:
    """Read a bounded chronological page of one signal's calculation trace."""
    if not 1 <= page <= 1000:
        raise ValueError("page must be between 1 and 1000")
    if not 1 <= page_size <= 10:
        raise ValueError("page_size must be between 1 and 10")
    trace_uuid = UUID(str(trace_id))
    offset = (page - 1) * page_size
    with _connect() as conn:
        total = conn.execute(
            "SELECT COUNT(*) FROM guardian_trace_events WHERE trace_id=%s",
            (trace_uuid,),
        ).fetchone()[0]
        rows = conn.execute(
            """SELECT occurred_at, component, operation, status, duration_ms, payload
               FROM guardian_trace_events WHERE trace_id=%s
               ORDER BY occurred_at ASC, event_id ASC LIMIT %s OFFSET %s""",
            (trace_uuid, page_size, offset),
        ).fetchall()
    keys = ("occurred_at", "component", "operation", "status", "duration_ms", "payload")
    return int(total), [dict(zip(keys, row)) for row in rows]


def record_paper_economic_terms(
    trace_id: str, *, stake: float, payout_rate: float,
    fee: float = 0.0, slippage_bps: float = 0.0,
) -> bool:
    """Store explicit per-observation assumptions once; never overwrite them.

    Returns True for a new row and False for an identical existing row.
    Conflicting re-submissions fail closed and require a separately reviewed
    correction workflow rather than silently changing historical assumptions.
    """
    from .economics import _finite_nonnegative, _finite_positive

    trace_uuid = UUID(str(trace_id))
    amount = _finite_positive(stake, "stake")
    payout = _finite_nonnegative(payout_rate, "payout_rate")
    charges = _finite_nonnegative(fee, "fee")
    slip = _finite_nonnegative(slippage_bps, "slippage_bps")
    if slip > 10_000:
        raise ValueError("slippage_bps cannot exceed 10,000")
    with _connect() as conn:
        observation = conn.execute(
            """SELECT result_integrity FROM guardian_paper_observations
               WHERE trace_id=%s""", (trace_uuid,)
        ).fetchone()
        if not observation:
            raise ValueError("paper observation does not exist")
        if observation[0] != "MATCH":
            raise ValueError("economic terms are allowed only for integrity-matched observations")
        inserted = conn.execute(
            """INSERT INTO guardian_paper_economic_terms
               (trace_id, stake, payout_rate, fee, slippage_bps)
               VALUES (%s,%s,%s,%s,%s)
               ON CONFLICT (trace_id) DO NOTHING
               RETURNING trace_id""",
            (trace_uuid, amount, payout, charges, slip),
        ).fetchone()
        if inserted:
            return True
        existing = conn.execute(
            """SELECT stake, payout_rate, fee, slippage_bps
               FROM guardian_paper_economic_terms WHERE trace_id=%s""",
            (trace_uuid,),
        ).fetchone()
    expected = (amount, payout, charges, slip)
    if existing is None or tuple(float(v) for v in existing) != expected:
        raise ValueError("conflicting immutable economic terms already exist for this trace")
    return False


def paper_observations_with_economic_terms(days: int = 30) -> tuple[list[dict[str, Any]], dict[str, dict[str, float]]]:
    """Read matched observations and their explicit immutable terms."""
    if not 1 <= days <= 365:
        raise ValueError("days must be between 1 and 365")
    with _connect() as conn:
        rows = conn.execute(
            """SELECT o.trace_id, o.result, o.result_integrity, o.occurred_at,
                      t.stake, t.payout_rate, t.fee, t.slippage_bps
               FROM guardian_paper_observations o
               LEFT JOIN guardian_paper_economic_terms t ON t.trace_id=o.trace_id
               WHERE o.occurred_at >= NOW() - (%s * INTERVAL '1 day')
               ORDER BY o.occurred_at ASC, o.trace_id ASC""",
            (days,),
        ).fetchall()
    observations: list[dict[str, Any]] = []
    terms: dict[str, dict[str, float]] = {}
    for trace_id, result, integrity, occurred_at, stake, payout, fee, slip in rows:
        key = str(trace_id)
        observations.append({
            "trace_id": key, "result": result,
            "result_integrity": integrity, "occurred_at": occurred_at,
        })
        if stake is not None:
            terms[key] = {
                "stake": float(stake), "payout_rate": float(payout),
                "fee": float(fee), "slippage_bps": float(slip),
            }
    return observations, terms


def pending_paper_trace_events(limit: int = 2000) -> list[dict[str, Any]]:
    """Fetch unledgered outcome/decision pairs without a short time-window cutoff.

    This scans only Guardian-owned trace storage. Outcomes are retried until a
    valid observation is inserted; successful inserts disappear from the queue.
    """
    if not 1 <= limit <= 20_000:
        raise ValueError("limit must be between 1 and 20000")
    with _connect() as conn:
        rows = conn.execute(
            """SELECT decision.payload, outcome.payload
               FROM (
                   SELECT DISTINCT ON (trace_id)
                          trace_id, event_id, occurred_at, payload
                   FROM guardian_trace_events
                   WHERE component='outcome.verification'
                   ORDER BY trace_id, occurred_at DESC, event_id DESC
               ) AS outcome
               JOIN LATERAL (
                   SELECT candidate.payload
                   FROM guardian_trace_events AS candidate
                   WHERE candidate.trace_id=outcome.trace_id
                     AND candidate.component='decision.final'
                   ORDER BY candidate.occurred_at DESC, candidate.event_id DESC
                   LIMIT 1
               ) AS decision ON TRUE
               WHERE NOT EXISTS (
                   SELECT 1 FROM guardian_paper_observations AS paper
                   WHERE paper.trace_id=outcome.trace_id
               )
               ORDER BY outcome.occurred_at ASC, outcome.event_id ASC
               LIMIT %s""",
            (limit,),
        ).fetchall()
    events: list[dict[str, Any]] = []
    for decision_payload, outcome_payload in rows:
        if isinstance(decision_payload, dict):
            events.append(decision_payload)
        if isinstance(outcome_payload, dict):
            events.append(outcome_payload)
    return events
