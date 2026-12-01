"""Basic Guardian self-health checks; never contacts the live trading database."""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from .config import settings


def check_health() -> dict[str, Any]:
    result: dict[str, Any] = {
        "checked_at": datetime.now(timezone.utc).isoformat(),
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
        result["status"] = "ok"
    except Exception as exc:
        result["checks"]["audit_database"] = {
            "status": "error", "error_type": type(exc).__name__,
            "message": str(exc)[:300],
        }
    return result
