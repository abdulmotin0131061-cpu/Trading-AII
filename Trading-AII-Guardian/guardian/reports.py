"""Dhaka-time daily operational reports from Guardian's own audit database."""
from __future__ import annotations
from datetime import datetime, date
from zoneinfo import ZoneInfo
from typing import Any
from psycopg.types.json import Jsonb
from .audit_store import _connect
from .notifications import send_telegram

TZ = ZoneInfo("Asia/Dhaka")


def build_daily_report(report_day: date | None = None) -> dict[str, Any]:
    day = report_day or datetime.now(TZ).date()
    start = datetime.combine(day, datetime.min.time(), TZ)
    end = datetime.combine(day, datetime.max.time(), TZ)
    with _connect() as conn:
        totals = conn.execute(
            """SELECT COUNT(*), COUNT(*) FILTER (WHERE status='error'),
                      COUNT(DISTINCT trace_id), COUNT(DISTINCT component)
               FROM guardian_trace_events
               WHERE occurred_at >= %s AND occurred_at <= %s""",
            (start, end),
        ).fetchone()
        issues = conn.execute(
            """SELECT severity, status, COUNT(*) FROM guardian_issues
               WHERE last_seen_at >= %s AND last_seen_at <= %s
               GROUP BY severity, status ORDER BY severity, status""",
            (start, end),
        ).fetchall()
        top_errors = conn.execute(
            """SELECT component, operation, COUNT(*) AS n
               FROM guardian_trace_events
               WHERE occurred_at >= %s AND occurred_at <= %s AND status='error'
               GROUP BY component, operation ORDER BY n DESC LIMIT 10""",
            (start, end),
        ).fetchall()
        outcomes = conn.execute(
            """SELECT payload->'outputs'->>'result' AS result, COUNT(*)
               FROM guardian_trace_events
               WHERE occurred_at >= %s AND occurred_at <= %s
                 AND component='outcome.verification'
               GROUP BY result""",
            (start, end),
        ).fetchall()
        outcome_counts = {r[0]: r[1] for r in outcomes if r[0]}
        decisive = outcome_counts.get("WIN", 0) + outcome_counts.get("LOSS", 0)
        win_rate = (outcome_counts.get("WIN", 0) / decisive * 100.0) if decisive else None
        report = {
            "date": day.isoformat(), "timezone": "Asia/Dhaka",
            "trace_events": totals[0], "error_events": totals[1],
            "signal_or_trace_groups": totals[2], "components_seen": totals[3],
            "verified_outcomes": outcome_counts,
            "verified_win_rate_percent": round(win_rate, 2) if win_rate is not None else None,
            "issue_counts": [{"severity": r[0], "status": r[1], "count": r[2]} for r in issues],
            "top_errors": [{"component": r[0], "operation": r[1], "count": r[2]} for r in top_errors],
        }
        conn.execute(
            """INSERT INTO guardian_daily_reports(report_date, timezone, report)
               VALUES (%s, 'Asia/Dhaka', %s)
               ON CONFLICT(report_date) DO UPDATE SET generated_at=NOW(), report=EXCLUDED.report""",
            (day, Jsonb(report)),
        )
    return report


def send_daily_report(report: dict[str, Any]) -> bool:
    text = (
        f"Trading-AII Guardian daily report — {report['date']} (Asia/Dhaka)\n"
        f"Trace events: {report['trace_events']}\n"
        f"Error events: {report['error_events']}\n"
        f"Trace groups: {report['signal_or_trace_groups']}\n"
        f"Components seen: {report['components_seen']}\n"
        f"Verified outcomes: {report.get('verified_outcomes', {})}\n"
        f"Verified win rate: {report.get('verified_win_rate_percent')}\n"
        f"Issues: {report['issue_counts']}\n"
        f"Top errors: {report['top_errors']}"
    )
    return send_telegram(text)
