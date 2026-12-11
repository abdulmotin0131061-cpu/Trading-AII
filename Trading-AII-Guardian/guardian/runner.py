"""Standalone Guardian worker. Run as a separate process from the trading bot."""
from __future__ import annotations
import logging
import hashlib
import os
import time
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo
from .audit_store import (initialize_database, _connect, claim_issue_notification,
                          release_issue_notification, last_sent_daily_report_day,
                          pending_paper_trace_events)
from .analysis import analyze_recent_events, format_diagnosis
from .issue_tracker import record_issue
from .memory import learning_context, record_memory_event
from .notifications import send_telegram
from .llm_analysis import analyze_issue_with_llm
from .reports import build_daily_report, send_daily_report
from .code_monitor import check_source_changes
from .config import settings
from .audit_store import (get_issue, record_issue_system_escalation, set_runtime_state,
                          get_runtime_state, create_improvement_proposal)
from .issue_commands import process_telegram_commands
from .issue_tracker import (has_new_evidence_since_user_action,
                          should_time_escalate_ignored_issue)
from .health import check_health, health_findings
from .purpose_monitor import refresh_purpose_inventories
from .root_cause import investigate_issue
from .improvement_advisor import build_improvement_proposal
from .bridge import record_stage
from .events import new_trace_id
from .lifecycle_integrity import reconcile_trade_lifecycle, reconcile_outcome_integrity
from .paper import sync_paper_ledger

TZ = ZoneInfo("Asia/Dhaka")
logger = logging.getLogger("trading_aii_guardian.runner")
_last_code_poll_monotonic = 0.0
_last_health_poll_monotonic = 0.0
_last_purpose_poll_monotonic = 0.0
_last_audit_db_failure_alert_monotonic = 0.0
_last_lifecycle_poll_monotonic = 0.0
_last_paper_poll_monotonic = 0.0


def _recent_events(hours: int = 1):
    with _connect() as conn:
        rows = conn.execute(
            """SELECT payload FROM guardian_trace_events
               WHERE occurred_at >= NOW() - (%s * INTERVAL '1 hour')
               ORDER BY occurred_at DESC LIMIT 5000""",
            (hours,),
        ).fetchall()
    return [r[0] for r in rows]


def _advance_escalation_baseline(issue_id: str, issue_status: str, delivered: bool) -> None:
    """Remember a successfully delivered repeat alert to prevent stale-evidence spam."""
    if delivered and issue_status in {"acknowledged", "ignored"}:
        record_issue_system_escalation(
            issue_id,
            "Guardian re-alerted after newer evidence or critical severity; "
            "future non-critical escalation requires newer evidence.",
        )


def _read_source_trade_snapshots():
    """Read a bounded source snapshot using a read-only PostgreSQL transaction."""
    if not settings.source_readonly_database_url:
        return []
    import psycopg
    with psycopg.connect(settings.source_readonly_database_url, connect_timeout=8) as conn:
        conn.execute("SET TRANSACTION READ ONLY")
        rows = conn.execute(
            """SELECT id, msg_sent, result_sent, status, result, updated_at,
                      final_decision_meta
               FROM trades
               WHERE status='RESULT_PROCESSING'
                  OR updated_at >= NOW() - INTERVAL '48 hours'
               ORDER BY updated_at DESC LIMIT 5000"""
        ).fetchall()
    snapshots = []
    for row in rows:
        meta = row[6] if isinstance(row[6], dict) else {}
        snapshots.append({"id": row[0], "msg_sent": row[1], "result_sent": row[2],
                          "status": row[3], "result": row[4], "updated_at": row[5],
                          "guardian_trace_id": meta.get("guardian_trace_id")})
    return snapshots


def _lifecycle_findings(events):
    return reconcile_trade_lifecycle(_read_source_trade_snapshots(), events)


def run_once():
    global _last_code_poll_monotonic, _last_health_poll_monotonic, _last_purpose_poll_monotonic
    global _last_audit_db_failure_alert_monotonic
    now_monotonic = time.monotonic()
    # Persist an explicit worker heartbeat for the independent watchdog.
    set_runtime_state("worker_heartbeat_at", datetime.now(timezone.utc).isoformat())
    mode = get_runtime_state("guardian_mode", "observer").lower()
    if mode not in {"observer", "investigator", "improvement"}:
        logger.warning("Unknown Guardian mode %r; falling back to observer", mode)
        mode = "observer"
        set_runtime_state("guardian_mode", mode)
    findings = []
    if now_monotonic - _last_health_poll_monotonic >= 300:
        _last_health_poll_monotonic = now_monotonic
        try:
            health_report = check_health()
            record_stage(
                trace_id=new_trace_id(), component="system.health",
                operation="periodic_health_check",
                outputs=health_report,
                decision={"health_status": health_report.get("status")},
                status="ok",
            )
            findings.extend(health_findings(health_report))
            audit_status = (health_report.get("checks", {}).get("audit_database", {}) or {}).get("status")
            if audit_status == "error":
                if now_monotonic - _last_audit_db_failure_alert_monotonic >= 3600:
                    sent = send_telegram(
                        "CRITICAL: Trading-AII Guardian cannot reach its own audit database. "
                        "Monitoring data may not be persisted. The live signal bot is not modified."
                    )
                    if sent:
                        _last_audit_db_failure_alert_monotonic = now_monotonic
            else:
                _last_audit_db_failure_alert_monotonic = 0.0
        except Exception:
            logger.exception("Guardian health check failed")
    events = _recent_events()
    findings.extend(analyze_recent_events(events))
    global _last_paper_poll_monotonic
    if now_monotonic - _last_paper_poll_monotonic >= 300:
        _last_paper_poll_monotonic = now_monotonic
        try:
            paper_events = pending_paper_trace_events(limit=2000)
            paper_status = sync_paper_ledger(paper_events)
            if paper_status["inserted"] or paper_status["mismatches"] or paper_status["skipped"]:
                logger.info(
                    "Paper ledger sync: inserted=%s result_price_mismatches=%s "
                    "incomplete_or_unmatched_skipped=%s",
                    paper_status["inserted"], paper_status["mismatches"], paper_status["skipped"],
                )
        except Exception:
            logger.exception("Read-only paper ledger synchronization failed")
    global _last_lifecycle_poll_monotonic
    if settings.source_readonly_database_url and (
        now_monotonic - _last_lifecycle_poll_monotonic >= 300
    ):
        _last_lifecycle_poll_monotonic = now_monotonic
        try:
            lifecycle_events = _recent_events(hours=48)
            source_snapshots = _read_source_trade_snapshots()
            findings.extend(reconcile_trade_lifecycle(source_snapshots, lifecycle_events))
            findings.extend(reconcile_outcome_integrity(
                source_snapshots, lifecycle_events,
                max(1, int(os.getenv("RESULT_PROCESSING_TIMEOUT_MINUTES", "10"))),
            ))
        except Exception:
            logger.exception("Read-only trade lifecycle reconciliation failed")
    if settings.source_github_repo and (
        now_monotonic - _last_code_poll_monotonic >= max(60, settings.code_poll_seconds)
    ):
        _last_code_poll_monotonic = now_monotonic
        try:
            source_finding = check_source_changes()
            if source_finding:
                findings.append(source_finding)
        except Exception:
            # Code-monitor failure is recorded locally; it must not stop event monitoring.
            logger.exception("Read-only GitHub source change check failed")
    purpose_interval = max(300, int(os.getenv("GUARDIAN_PURPOSE_POLL_SECONDS", "21600")))
    if settings.source_github_repo and (
        now_monotonic - _last_purpose_poll_monotonic >= purpose_interval
    ):
        try:
            inventories = refresh_purpose_inventories(runtime_events=_recent_events(hours=24))
            _last_purpose_poll_monotonic = now_monotonic
            for inventory in inventories:
                logger.info(
                    "Purpose inventory refreshed: path=%s functions=%s runtime_observed=%s "
                    "ambiguous=%s commit=%s",
                    inventory.get("source_path"), inventory.get("function_count"),
                    inventory.get("runtime_observed_count"), inventory.get("ambiguous_call_count"),
                    str(inventory.get("commit_sha", ""))[:12],
                )
        except Exception:
            # Retry transient GitHub/API failures after five minutes, not six hours.
            _last_purpose_poll_monotonic = now_monotonic - purpose_interval + 300
            logger.exception("Runtime-aware source purpose inventory refresh failed")
    for finding in findings:
        issue_id = record_issue(**finding)
        current_issue = get_issue(issue_id)
        if not current_issue:
            continue
        issue_status = current_issue["status"]
        severity = str(current_issue["severity"]).lower()
        prior_context = {}
        if mode in {"investigator", "improvement"} and severity in {"warning", "critical"}:
            try:
                prior_context = learning_context(issue_id, limit=30)
            except Exception as exc:
                logger.warning("Could not load prior audit memory for %s (%s)",
                               issue_id, type(exc).__name__)
        investigation = (
            investigate_issue(finding, events, prior_context=prior_context)
            if mode in {"investigator", "improvement"} and severity in {"warning", "critical"}
            else None
        )
        if investigation:
            hypotheses = investigation.get("hypotheses") or []
            first = hypotheses[0] if hypotheses else {}
            latest = str((finding.get("evidence") or {}).get("latest_event_at") or "")
            key_suffix = latest or hashlib.sha256(
                str(first.get("candidate", "no-hypothesis")).encode("utf-8")
            ).hexdigest()[:16]
            try:
                record_memory_event(
                    issue_id=issue_id, fingerprint=issue_id.removeprefix("guardian-"),
                    event_kind="diagnosis_recorded",
                    event_key=f"diagnosis:{issue_id}:{key_suffix}"[:200],
                    metadata={
                        "component": finding.get("component"),
                        "symptom": finding.get("symptom"),
                        "hypothesis_count": len(hypotheses),
                        "confidence_band": first.get("confidence", "unknown"),
                        "hypothesis_summary": first.get("candidate", "No hypothesis recorded"),
                        "latest_event_at": latest,
                    },
                )
            except Exception as exc:
                logger.warning("Could not persist diagnosis memory for %s (%s)",
                               issue_id, type(exc).__name__)
        proposal_id = None
        if mode == "improvement" and investigation:
            proposal = build_improvement_proposal(finding, issue_id, investigation)
            if proposal:
                proposal_id = create_improvement_proposal(proposal)
        # Respect user decisions; re-alert only on materially newer evidence,
        # unless the issue is critical. User-reported fixes are reopened by the
        # database only when a later event timestamp is observed.
        newer_evidence = has_new_evidence_since_user_action(current_issue)
        time_escalation = (
            issue_status == "ignored"
            and should_time_escalate_ignored_issue(current_issue)
        )
        if (
            issue_status in {"acknowledged", "ignored"}
            and severity != "critical"
            and not newer_evidence
            and not time_escalation
        ):
            continue
        if issue_status == "user_reported_fixed":
            continue
        cooldown = 1 if severity == "critical" else 6
        if claim_issue_notification(issue_id, cooldown_hours=cooldown):
            diagnosis = format_diagnosis(finding)
            if investigation:
                diagnosis += "\n\nEvidence-linked investigation (hypotheses, not confirmed causes):"
                for hypothesis in investigation["hypotheses"][:2]:
                    diagnosis += (
                        "\n- " + str(hypothesis.get("candidate"))
                        + " | confidence: " + str(hypothesis.get("confidence"))
                        + " | next: " + str(hypothesis.get("next_verification"))
                    )
            if time_escalation:
                diagnosis += (
                    "\n\nসময়ভিত্তিক escalation: তুমি issue-টি ignore করার পরও এটি "
                    "Guardian-এর বর্তমান পর্যবেক্ষণে সক্রিয় আছে। ২৪ ঘণ্টার বিরতির পর আবার জানাচ্ছি।"
                )
            elif issue_status in {"acknowledged", "ignored", "user_reported_fixed"}:
                diagnosis += (
                    "\n\nএই সমস্যাটি আগে তোমাকে জানানো/তোমার দ্বারা acknowledge করা হয়েছিল। "
                    "নতুন পর্যবেক্ষণে Critical Risk থাকায় আবার জানাচ্ছি।"
                )
            if proposal_id:
                diagnosis += (
                    "\n\nImprovement proposal saved: " + proposal_id
                    + "\nApprove isolated testing only with: /approve-test " + proposal_id
                )
            llm_finding = dict(finding)
            llm_finding["historical_context"] = prior_context
            ai_hypotheses = (
                analyze_issue_with_llm(llm_finding)
                if mode in {"investigator", "improvement"} else None
            )
            if ai_hypotheses:
                diagnosis += "\n\nOptional AI hypotheses (not confirmed root cause):\n" + ai_hypotheses
            delivered = send_telegram(diagnosis + f"\nIssue ID: {issue_id}")
            if not delivered:
                release_issue_notification(issue_id)
            _advance_escalation_baseline(issue_id, issue_status, delivered)


def run_forever():
    initialize_database()
    last_report_day = last_sent_daily_report_day()
    while True:
        try:
            process_telegram_commands()
            run_once()
            now = datetime.now(TZ)
            # Send any missing previous-day report after Dhaka midnight,
            # including after a worker restart or a short outage.
            target_report_day = now.date() - timedelta(days=1)
            next_report_day = (
                last_report_day + timedelta(days=1)
                if last_report_day is not None else target_report_day
            )
            if next_report_day <= target_report_day:
                report = build_daily_report(next_report_day)
                if send_daily_report(report):
                    last_report_day = next_report_day
        except Exception:
            logger.exception("Guardian worker cycle failed")
        time.sleep(max(10, int(os.getenv("GUARDIAN_POLL_SECONDS", "60"))))


if __name__ == "__main__":
    logging.basicConfig(level=os.getenv("GUARDIAN_LOG_LEVEL", "INFO"))
    run_forever()
