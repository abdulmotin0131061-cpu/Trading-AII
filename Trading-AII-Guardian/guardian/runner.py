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
from .reports import build_daily_report, send_daily_report

TZ = ZoneInfo("Asia/Dhaka")
logger = logging.getLogger("trading_aii_guardian.runner")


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
    events = _recent_events()
    for finding in analyze_recent_events(events):
        issue_id = record_issue(**finding)
        if claim_issue_notification(issue_id, cooldown_hours=6):
            delivered = send_telegram(format_diagnosis(finding) + f"\nIssue ID: {issue_id}")
            if not delivered:
                release_issue_notification(issue_id)


def run_forever():
    initialize_database()
    last_report_day = None
    while True:
        try:
            run_once()
            now = datetime.now(TZ)
            # Send yesterday's complete report shortly after Dhaka midnight.
            if now.hour == 0 and now.minute < 5 and last_report_day != now.date():
                report = build_daily_report(now.date() - timedelta(days=1))
                send_daily_report(report)
                last_report_day = now.date()
        except Exception:
            logger.exception("Guardian worker cycle failed")
        time.sleep(max(10, int(os.getenv("GUARDIAN_POLL_SECONDS", "60"))))


if __name__ == "__main__":
    logging.basicConfig(level=os.getenv("GUARDIAN_LOG_LEVEL", "INFO"))
    run_forever()
