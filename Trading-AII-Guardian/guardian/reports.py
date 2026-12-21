"""Dhaka-time daily operational reports from Guardian's own audit database."""
from __future__ import annotations
from datetime import datetime, date
from zoneinfo import ZoneInfo
from typing import Any
from psycopg.types.json import Jsonb
from .audit_store import _connect, mark_daily_report_sent
from .notifications import send_telegram
from .performance import analyze_verified_outcomes

TZ = ZoneInfo("Asia/Dhaka")


def _purpose_inventory_summary(row) -> dict[str, Any]:
    inventory = row[4] or {}
    functions = inventory.get("functions", [])
    updated_at = row[5]
    return {
        "repository": row[0], "git_ref": row[1], "source_path": row[2],
        "commit_sha": row[3],
        "updated_at": updated_at.isoformat() if hasattr(updated_at, "isoformat") else str(updated_at),
        "function_count": inventory.get("function_count", len(functions)),
        "dependency_edge_count": inventory.get("dependency_edge_count", 0),
        "ambiguous_call_count": inventory.get("ambiguous_call_count", 0),
        "runtime_observed_count": sum(
            item.get("runtime_observation") == "OBSERVED" for item in functions
        ),
        "runtime_ambiguous_count": sum(
            item.get("runtime_observation") == "AMBIGUOUS_RUNTIME_MATCH"
            for item in functions
        ),
        "not_seen_in_window_count": sum(
            item.get("runtime_observation") == "NOT_SEEN_IN_WINDOW"
            for item in functions
        ),
        "semantic_certainty": inventory.get("semantic_certainty"),
    }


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
        signals_created = conn.execute(
            """SELECT COUNT(*) FROM guardian_trace_events
               WHERE occurred_at >= %s AND occurred_at <= %s
                 AND component='signal.output'
                 AND payload->'decision'->>'signal_created'='true'""",
            (start, end),
        ).fetchone()[0]
        latest_health = conn.execute(
            """SELECT payload FROM guardian_trace_events
               WHERE occurred_at >= %s AND occurred_at <= %s
                 AND component='system.health'
               ORDER BY occurred_at DESC LIMIT 1""",
            (start, end),
        ).fetchone()
        code_changes = conn.execute(
            """SELECT title, evidence FROM guardian_issues
               WHERE last_seen_at >= %s AND last_seen_at <= %s
                 AND evidence ? 'current_commit'
               ORDER BY last_seen_at DESC LIMIT 20""",
            (start, end),
        ).fetchall()
        proposals = conn.execute(
            """SELECT proposal_id, title, status, risk_level
               FROM guardian_improvement_proposals
               WHERE created_at >= %s AND created_at <= %s
               ORDER BY created_at DESC LIMIT 20""",
            (start, end),
        ).fetchall()
        resolved_issues = conn.execute(
            """SELECT issue_id, title, severity FROM guardian_issues
               WHERE resolved_at >= %s AND resolved_at <= %s
               ORDER BY resolved_at DESC LIMIT 50""",
            (start, end),
        ).fetchall()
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
        purpose_rows = conn.execute(
            """SELECT DISTINCT ON (repository, git_ref, source_path)
                      repository, git_ref, source_path, commit_sha, inventory, updated_at
               FROM guardian_purpose_inventories
               ORDER BY repository, git_ref, source_path, updated_at DESC"""
        ).fetchall()
        outcome_rows = conn.execute(
            """SELECT payload FROM guardian_trace_events
               WHERE occurred_at >= %s AND occurred_at <= %s
                 AND component='outcome.verification'
               ORDER BY occurred_at ASC""",
            (start, end),
        ).fetchall()
        performance = analyze_verified_outcomes([row[0] for row in outcome_rows])
        outcome_counts = {key: performance.get(key, 0)
                          for key in ("wins", "losses", "draws")}
        win_rate = performance.get("win_rate_percent")
        purpose_inventories = [_purpose_inventory_summary(row) for row in purpose_rows]
        report = {
            "date": day.isoformat(), "timezone": "Asia/Dhaka",
            "trace_events": totals[0], "error_events": totals[1],
            "signal_or_trace_groups": totals[2], "components_seen": totals[3],
            "signals_created": signals_created,
            "verified_trades": performance["verified_outcomes"],
            "unverified_signals": max(0, signals_created - performance["verified_outcomes"]),
            "latest_system_health": (latest_health[0].get("outputs")
                                     if latest_health else None),
            "code_changes": [{"title": row[0], "evidence": row[1]} for row in code_changes],
            "purpose_inventories": purpose_inventories,
            "resolved_issues": [{"issue_id": row[0], "title": row[1], "severity": row[2]}
                                for row in resolved_issues],
            "improvement_suggestions": [
                {"proposal_id": row[0], "title": row[1], "status": row[2], "risk_level": row[3]}
                for row in proposals
            ],
            "tomorrow_monitoring_plan": [
                "Continue collecting complete signal and calculation traces",
                "Watch market-data freshness and repeated API errors",
                "Reassess asset/regime performance when minimum sample sizes are met",
                "Do not change live strategy without separate approval",
            ],
            "verified_outcomes": outcome_counts,
            "verified_win_rate_percent": win_rate,
            "trading_performance": performance,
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
    perf = report.get("trading_performance", {})
    health = report.get("latest_system_health")
    trace_writer = (health or {}).get("checks", {}).get("trace_writer", {})
    text = (
        f"Trading-AII Guardian daily report — {report['date']} (Asia/Dhaka)\n"
        f"Signals: {report.get('signals_created', 0)} | Verified trades: {report.get('verified_trades', 0)} | "
        f"Awaiting result: {report.get('unverified_signals', 0)}\n"
        f"WIN/LOSS/DRAW: {report.get('verified_outcomes', {})}\n"
        f"Win rate: {report.get('verified_win_rate_percent')}% | "
        f"Longest W/L streak: {perf.get('longest_win_streak', 0)}/{perf.get('longest_loss_streak', 0)}\n"
        f"Unit expectancy (+1/-1 assumption only): {perf.get('unit_expectancy_equal_win_loss_assumption')}\n"
        f"Profit factor: {perf.get('profit_factor', 'Unavailable')} | "
        f"Max drawdown: {perf.get('max_drawdown_in_recorded_pnl_units', 'Unavailable')}\n"
        f"Monetary metrics: {perf.get('monetary_metrics_status', 'Unavailable')}\n"
        f"True expectancy: {perf.get('expectancy_status', 'Unavailable')}\n"
        f"Best/Worst asset: {perf.get('asset_leaders', {}).get('best')}/"
        f"{perf.get('asset_leaders', {}).get('worst')} "
        f"({perf.get('asset_leaders', {}).get('status')})\n"
        f"Best/Worst ADX/SMA regime: {perf.get('market_regime_leaders', {}).get('best')}/"
        f"{perf.get('market_regime_leaders', {}).get('worst')}\n"
        f"Best/Worst ATR volatility state: {perf.get('market_condition_leaders', {}).get('best')}/"
        f"{perf.get('market_condition_leaders', {}).get('worst')}\n"
        f"Issues: {report['issue_counts'][:8]} | Resolved: {len(report.get('resolved_issues', []))}\n"
        f"Code changes: {len(report.get('code_changes', []))} | "
        f"System health: {health.get('status') if health else 'No health snapshot'} | "
        f"Trace writer: {trace_writer.get('status', 'unknown')} "
        f"(queue {trace_writer.get('queue_size', 0)}/{trace_writer.get('queue_capacity', 0)}, "
        f"dropped {trace_writer.get('dropped_events', 0)})\n"
        f"Purpose inventory: {[(x['source_path'], x['function_count'], x['runtime_observed_count'], x['not_seen_in_window_count']) for x in report.get('purpose_inventories', [])]}\n"
        f"Improvement suggestions: {report.get('improvement_suggestions', [])}\n"
        f"Tomorrow: {'; '.join(report.get('tomorrow_monitoring_plan', []))}\n"
        f"Top errors: {report['top_errors'][:5]}"
    )
    delivered = send_telegram(text)
    if delivered:
        mark_daily_report_sent(report["date"])
    return delivered
