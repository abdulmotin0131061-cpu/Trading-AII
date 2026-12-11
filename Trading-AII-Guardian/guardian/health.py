"""Guardian and source-data health checks; source DB connection is read-only."""
from __future__ import annotations

import os
import shutil
import socket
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
                required_columns = ["id", "status", "result", "updated_at",
                                    "final_decision_meta", "msg_sent", "result_sent"]
                found = conn.execute(
                    """SELECT column_name FROM information_schema.columns
                       WHERE table_schema = current_schema() AND table_name = 'trades'
                         AND column_name = ANY(%s)""",
                    (required_columns,),
                ).fetchall()
                missing = sorted(set(required_columns) - {row[0] for row in found})
        return {"status": "ok" if is_read_only and not missing else "warning",
                "transaction_read_only": is_read_only, "query_test": "SELECT 1",
                "trade_table_schema": "ok" if not missing else "incomplete",
                "missing_trade_columns": missing}
    except Exception as exc:
        return {"status": "error", "error_type": type(exc).__name__}


def _backup_storage_health() -> dict[str, Any]:
    """Check configured backup destination without assuming a mount is durable."""
    if os.getenv("GUARDIAN_BACKUP_SCHEDULER_ENABLED", "false").strip().lower() != "true":
        return {"status": "not_configured", "note": "Scheduled backups are disabled"}
    raw = os.getenv("GUARDIAN_BACKUP_DIR", "").strip()
    if not raw:
        return {"status": "error", "reason": "GUARDIAN_BACKUP_DIR is empty"}
    path = Path(raw).expanduser()
    if path.is_symlink():
        return {"status": "error", "reason": "backup directory must not be a symbolic link"}
    if not path.exists() or not path.is_dir():
        return {"status": "error", "reason": "backup directory is missing or not a directory"}
    if not os.access(path, os.W_OK | os.X_OK):
        return {"status": "error", "reason": "backup directory is not writable"}
    try:
        usage = shutil.disk_usage(path)
    except OSError as exc:
        return {"status": "error", "error_type": type(exc).__name__}
    free_percent = round(usage.free / usage.total * 100, 2) if usage.total else None
    return {
        "status": "warning" if free_percent is not None and free_percent < 10 else "ok",
        "path_configured": True,
        "free_bytes": usage.free,
        "free_percent": free_percent,
        "durability": "not_verifiable",
        "note": "A writable path does not prove that the platform mounted persistent storage.",
    }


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

    available_memory_percent = None
    try:
        memory = {}
        for line in Path("/proc/meminfo").read_text(encoding="utf-8").splitlines():
            key, value = line.split(":", 1)
            memory[key] = int(value.strip().split()[0])
        total_kb = memory.get("MemTotal", 0)
        available_kb = memory.get("MemAvailable", 0)
        if total_kb > 0:
            available_memory_percent = round(available_kb / total_kb * 100, 2)
    except (OSError, ValueError, IndexError):
        pass

    cpu_load_1m = None
    cpu_count = os.cpu_count() or 1
    try:
        cpu_load_1m = round(os.getloadavg()[0], 2)
    except (AttributeError, OSError):
        pass
    warnings = []
    if disk_free_percent is not None and disk_free_percent < 10:
        warnings.append("low_disk_space")
    if available_memory_percent is not None and available_memory_percent < 5:
        warnings.append("low_system_memory")
    if cpu_load_1m is not None and cpu_load_1m > cpu_count * 2:
        warnings.append("high_system_load")
    return {
        "status": "warning" if warnings else "ok",
        "warnings": warnings,
        "disk_free_bytes": disk.free,
        "disk_free_percent": disk_free_percent,
        "process_peak_rss_mb": memory_peak_mb,
        "system_memory_available_percent": available_memory_percent,
        "cpu_load_1m": cpu_load_1m,
        "cpu_count": cpu_count,
        "resource_note": "CPU load is system-wide; peak RSS is process high-water mark, not live memory usage.",
    }


def _clock_health(conn, now: datetime) -> dict[str, Any]:
    try:
        database_now = conn.execute("SELECT NOW()").fetchone()[0]
        if database_now.tzinfo is None:
            database_now = database_now.replace(tzinfo=timezone.utc)
        offset = abs((now - database_now.astimezone(timezone.utc)).total_seconds())
        return {
            "status": "warning" if offset > 5 else "ok",
            "system_database_clock_offset_seconds": round(offset, 3),
            "warning_threshold_seconds": 5,
            "database_time": database_now.isoformat(),
        }
    except Exception as exc:
        return {"status": "error", "error_type": type(exc).__name__}


def _tcp_probe(host: str, port: int = 443, timeout: float = 3.0) -> dict[str, Any]:
    started = datetime.now(timezone.utc)
    try:
        with socket.create_connection((host, port), timeout=timeout):
            elapsed = (datetime.now(timezone.utc) - started).total_seconds() * 1000
        return {"status": "ok", "host": host, "port": port, "latency_ms": round(elapsed, 2)}
    except OSError as exc:
        return {"status": "error", "host": host, "port": port, "error_type": type(exc).__name__}


def _network_health() -> dict[str, Any]:
    checks = {"market_data_provider": _tcp_probe(settings.market_data_host)}
    telegram_configured = bool(os.getenv("GUARDIAN_TELEGRAM_BOT_TOKEN", "").strip())
    if telegram_configured:
        checks["telegram_api"] = _tcp_probe("api.telegram.org")
    statuses = [item["status"] for item in checks.values()]
    return {
        "status": "ok" if all(value == "ok" for value in statuses) else "warning",
        "checks": checks,
        "note": "TCP reachability only; does not prove API authentication, rate limits or data correctness.",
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
    from .trace import get_trace_writer_health
    result["checks"]["trace_writer"] = get_trace_writer_health()
    if not settings.audit_database_url:
        result["checks"]["audit_database"] = {"status": "not_configured"}
        return result
    try:
        from .audit_store import _connect
        with _connect() as conn:
            db_started = datetime.now(timezone.utc)
            conn.execute("SELECT 1").fetchone()
            db_latency_ms = (datetime.now(timezone.utc) - db_started).total_seconds() * 1000
            required_tables = [
                "guardian_trace_events", "guardian_issues", "guardian_runtime_state",
                "guardian_notification_log", "guardian_daily_reports",
                "guardian_code_snapshots", "guardian_validation_runs",
                "guardian_improvement_proposals", "guardian_purpose_inventories", "guardian_paper_observations",
            ]
            table_status = {}
            for table in required_tables:
                table_status[table] = conn.execute(
                    "SELECT to_regclass(%s) IS NOT NULL", (f"public.{table}",)
                ).fetchone()[0]
            missing_tables = [table for table, exists in table_status.items() if not exists]
            result["checks"]["audit_database"] = {
                "status": "warning" if missing_tables else "ok",
                "query_latency_ms": round(db_latency_ms, 2),
                "schema_status": "incomplete" if missing_tables else "ok",
                "missing_tables": missing_tables,
            }
            result["checks"]["market_data"] = _market_data_health(conn, now)
            result["checks"]["clock"] = _clock_health(conn, now)
    except Exception as exc:
        result["checks"]["audit_database"] = {
            "status": "error", "error_type": type(exc).__name__,
        }
        return result

    result["checks"]["source_database_readonly"] = _source_database_health()
    result["checks"]["backup_storage"] = _backup_storage_health()
    result["checks"]["resources"] = _resource_health()
    result["checks"]["network"] = _network_health()
    statuses = [item.get("status") for item in result["checks"].values()]
    result["status"] = (
        "ok" if all(status in {"ok", "not_configured", "idle"} for status in statuses)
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
                "severity": "critical" if name in {"audit_database", "trace_writer"}
                and status == "error" else "warning",
                "evidence": {
                    **check,
                    "health_checked_at": health.get("checked_at"),
                    "confidence": "direct health-check observation; root cause not inferred",
                },
            })
    return findings
