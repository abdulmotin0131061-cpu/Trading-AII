"""Independent watchdog for the Guardian worker.

Run this as a separate process/container from guardian.runner. It detects a
missing/stale worker heartbeat and alerts the configured private Telegram chat.
It does not restart or modify the trading bot.
"""
from __future__ import annotations

import logging
import os
import time
from datetime import datetime, timezone
from typing import Any

from .audit_store import get_runtime_state, set_runtime_state
from .notifications import send_telegram

logger = logging.getLogger("trading_aii_guardian.watchdog")


def evaluate_heartbeat(heartbeat_value: str | None, now: datetime,
                       stale_after_seconds: int = 180) -> dict[str, Any]:
    """Classify heartbeat freshness; malformed/missing values fail closed."""
    if not heartbeat_value:
        return {"status": "missing", "age_seconds": None}
    try:
        heartbeat = datetime.fromisoformat(heartbeat_value.replace("Z", "+00:00"))
        if heartbeat.tzinfo is None:
            heartbeat = heartbeat.replace(tzinfo=timezone.utc)
        age = (now - heartbeat.astimezone(timezone.utc)).total_seconds()
    except (TypeError, ValueError):
        return {"status": "invalid", "age_seconds": None}
    if age < -30:
        return {"status": "clock_skew", "age_seconds": round(age, 2)}
    age = max(0.0, age)
    return {
        "status": "stale" if age > stale_after_seconds else "ok",
        "age_seconds": round(age, 2),
    }


def check_worker_heartbeat(now: datetime | None = None,
                            stale_after_seconds: int | None = None) -> dict[str, Any]:
    now = now or datetime.now(timezone.utc)
    threshold = stale_after_seconds or max(60, int(os.getenv("GUARDIAN_WATCHDOG_STALE_SECONDS", "180")))
    heartbeat = get_runtime_state("worker_heartbeat_at", "")
    result = evaluate_heartbeat(heartbeat, now, threshold)
    result["checked_at"] = now.astimezone(timezone.utc).isoformat()
    result["stale_after_seconds"] = threshold
    return result


def watchdog_once() -> dict[str, Any]:
    """Alert once per outage and once on recovery; state persists in Guardian DB."""
    try:
        result = check_worker_heartbeat()
    except Exception as exc:
        logger.error("Watchdog cannot query Guardian database (%s)", type(exc).__name__)
        return {"status": "watchdog_database_error", "error_type": type(exc).__name__}

    previous = get_runtime_state("watchdog_worker_state", "unknown")
    current = result["status"]
    unhealthy = current != "ok"
    if unhealthy and previous != "unhealthy":
        message = (
            "CRITICAL: Trading-AII Guardian worker heartbeat is "
            f"{current}. Age: {result.get('age_seconds')} seconds. "
            "The independent watchdog is alive; inspect the Guardian worker. "
            "No trading action or code change was performed."
        )
        if send_telegram(message):
            set_runtime_state("watchdog_worker_state", "unhealthy")
            set_runtime_state("watchdog_last_alert_at", datetime.now(timezone.utc).isoformat())
    elif not unhealthy and previous == "unhealthy":
        if send_telegram(
            "RECOVERED: Trading-AII Guardian worker heartbeat is active again. "
            f"Latest heartbeat age: {result.get('age_seconds')} seconds."
        ):
            set_runtime_state("watchdog_worker_state", "healthy")
    elif not unhealthy and previous == "unknown":
        set_runtime_state("watchdog_worker_state", "healthy")
    return result


def run_forever() -> None:
    interval = max(15, int(os.getenv("GUARDIAN_WATCHDOG_POLL_SECONDS", "30")))
    logger.info("Independent Guardian watchdog started; poll interval=%s seconds", interval)
    while True:
        try:
            watchdog_once()
        except Exception:
            logger.exception("Independent watchdog cycle failed")
        time.sleep(interval)


if __name__ == "__main__":
    logging.basicConfig(level=os.getenv("GUARDIAN_LOG_LEVEL", "INFO"))
    run_forever()
