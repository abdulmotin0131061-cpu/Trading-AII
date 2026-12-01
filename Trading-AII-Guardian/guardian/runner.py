"""Standalone Guardian worker. Run as a separate process from the trading bot."""
from __future__ import annotations
import logging
import os
import time
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo
from .audit_store import initialize_database, _connect, claim_issue_notification, release_issue_notification
from .analysis import analyze_recent_events, format_diagnosis
from .issue_tracker import record_issue
from .notifications import send_telegram
from .llm_analysis import analyze_issue_with_llm
from .reports import build_daily_report, send_daily_report
from .code_monitor import check_source_changes
from .config import settings

TZ = ZoneInfo("Asia/Dhaka")
logger = logging.getLogger("trading_aii_guardian.runner")
_last_code_poll_monotonic = 0.0


def _recent_events(hours: int = 1):
    with _connect() as conn:
        rows = conn.execute(
            """SELECT payload FROM guardian_trace_events
               WHERE occurred_at >= NOW() - (%s * INTERVAL '1 hour')
               ORDER BY occurred_at DESC LIMIT 5000""",
            (hours,),
        ).fetchall()
    return [r[0] for r in rows]


def run_once():
    global _last_code_poll_monotonic
    events = _recent_events()
    findings = analyze_recent_events(events)
    now_monotonic = time.monotonic()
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
    for finding in findings:
        issue_id = record_issue(**finding)
        if claim_issue_notification(issue_id, cooldown_hours=6):
            diagnosis = format_diagnosis(finding)
            ai_hypotheses = analyze_issue_with_llm(finding)
            if ai_hypotheses:
                diagnosis += "\n\nOptional AI hypotheses (not confirmed root cause):\n" + ai_hypotheses
            delivered = send_telegram(diagnosis + f"\nIssue ID: {issue_id}")
            if not delivered:
                release_issue_notification(issue_id)


def run_forever():
    initialize_database()
    with _connect() as conn:
        row = conn.execute("SELECT MAX(report_date) FROM guardian_daily_reports").fetchone()
    last_report_day = row[0] if row and row[0] else None
    while True:
        try:
            run_once()
            now = datetime.now(TZ)
            # Send any missing previous-day report after Dhaka midnight,
            # including after a worker restart or a short outage.
            report_day = now.date() - timedelta(days=1)
            if last_report_day is None or report_day > last_report_day:
                report = build_daily_report(report_day)
                if send_daily_report(report):
                    last_report_day = report_day
        except Exception:
            logger.exception("Guardian worker cycle failed")
        time.sleep(max(10, int(os.getenv("GUARDIAN_POLL_SECONDS", "60"))))


if __name__ == "__main__":
    logging.basicConfig(level=os.getenv("GUARDIAN_LOG_LEVEL", "INFO"))
    run_forever()
