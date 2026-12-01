"""Guardian and source-data health checks; source DB connection is read-only."""
from __future__ import annotations

import os
import shutil
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .config import settings


def _market_data_health(conn, now: datetime) -> dict[str, Any]:
    row = conn.execute(
        """SELECT MAX(occurred_at),
                  COUNT(*) FILTER (WHERE status='error'),
                  COUNT(*)
           FROM guardian_trace_events
           WHERE component='market_data.batch_response'
             AND occurred_at >= NOW() - INTERVAL '1 hour'"""
    ).fetchone()
    latest, errors, total = row
    if not total or latest is None:
        return {"status": "unknown", "reason": "no market-data response events in the last hour",
                "events_last_hour": int(total or 0)}
    age = max(0.0, (now - latest).total_seconds())
    stale_limit = max(30, settings.market_data_stale_seconds)
    error_count = int(errors or 0)
    error_ratio = error_count / int(total)
    degraded_error_rate = error_count >= 3 or (int(total) >= 5 and error_ratio >= 0.20)
    status = "stale" if age > stale_limit else ("warning" if degraded_error_rate else "ok")
    return {
        "status": status, "latest_event_at": latest.isoformat(),
        "age_seconds": round(age, 2), "stale_threshold_seconds": stale_limit,
        "events_last_hour": int(total), "error_events_last_hour": error_count,
        "error_ratio": round(error_ratio, 4),
        "error_warning_rule": "at least 3 errors or >=20% errors when at least 5 events",
    }


def _source_database_health() -> dict[str, Any]:
    if not settings.source_readonly_database_url:
        return {"status": "not_configured", "note": "Optional read-only source DB URL not supplied"}
    try:
        import psycopg
        with psycopg.connect(settings.source_readonly_database_url, connect_timeout=5) as conn:
            with conn.transaction():
                conn.execute("SET TRANSACTION READ ONLY")
                is_read_only = conn.execute("SHOW transaction_read_only").fetchone()[0] == "on"
                conn.execute("SELECT 1").fetchone()
        return {"status": "ok" if is_read_only else "error",
                "transaction_read_only": is_read_only, "query_test": "SELECT 1"}
    except Exception as exc:
        return {"status": "error", "error_type": type(exc).__name__}


def _resource_health() -> dict[str, Any]:
    path = Path(os.getenv("GUARDIAN_DATA_DIR", ".")).resolve()
    try:
        disk = shutil.disk_usage(path)
        disk_free_percent = round(disk.free / disk.total * 100, 2) if disk.total else None
    except OSError as exc:
        return {"status": "error", "error_type": type(exc).__name__}
    try:
        import resource
        max_rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        # Linux reports KiB; macOS reports bytes. Container deployment is Linux.
        memory_peak_mb = round(max_rss / 1024, 2)
    except (ImportError, OSError, ValueError):
        memory_peak_mb = None
    return {
        "status": "warning" if disk_free_percent is not None and disk_free_percent < 10 else "ok",
        "disk_free_bytes": disk.free,
        "disk_free_percent": disk_free_percent,
        "process_peak_rss_mb": memory_peak_mb,
        "resource_note": "Peak RSS is process high-water mark, not live memory usage.",
    }


def check_health() -> dict[str, Any]:
    now = datetime.now(timezone.utc)
    result: dict[str, Any] = {
        "checked_at": now.isoformat(),
        "guardian_database_configured": bool(settings.audit_database_url),
        "source_database_configured": bool(settings.source_readonly_database_url),
        "status": "degraded",
        "checks": {},
    }
    if not settings.audit_database_url:
        result["checks"]["audit_database"] = {"status": "not_configured"}
        return result
    try:
        from .audit_store import _connect
        with _connect() as conn:
            conn.execute("SELECT 1").fetchone()
            result["checks"]["audit_database"] = {"status": "ok"}
            result["checks"]["market_data"] = _market_data_health(conn, now)
    except Exception as exc:
        result["checks"]["audit_database"] = {
            "status": "error", "error_type": type(exc).__name__,
        }
        return result

    result["checks"]["source_database_readonly"] = _source_database_health()
    result["checks"]["resources"] = _resource_health()
    statuses = [item.get("status") for item in result["checks"].values()]
    result["status"] = (
        "ok" if all(status in {"ok", "not_configured"} for status in statuses)
        else "degraded"
    )
    return result


def health_findings(health: dict[str, Any]) -> list[dict[str, Any]]:
    findings = []
    for name, check in (health.get("checks") or {}).items():
        status = check.get("status")
        if status in {"error", "stale", "warning"}:
            findings.append({
                "component": f"system_health.{name}",
                "symptom": f"{status}_health_check",
                "title": f"Guardian health check: {name} is {status}",
                "severity": "critical" if name == "audit_database" else "warning",
                "evidence": {
                    **check,
                    "health_checked_at": health.get("checked_at"),
                    "latest_event_at": health.get("checked_at", ""),
                    "confidence": "direct health-check observation; root cause not inferred",
                },
            })
    return findings
