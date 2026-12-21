"""Optional scheduled backups for the Guardian-owned PostgreSQL database.

This is a separate opt-in process. It is never started by the main Guardian
runner or Dockerfile, and it refuses daemon mode unless explicitly enabled.
"""
from __future__ import annotations

import argparse
import json
import logging
import os
import time
from pathlib import Path
from typing import Any

from .backup import create_backup, prune_backups

logger = logging.getLogger("trading_aii_guardian.backup_scheduler")


def _bounded_int(name: str, default: int, minimum: int, maximum: int) -> int:
    try:
        value = int(os.getenv(name, str(default)))
    except ValueError as exc:
        raise ValueError(f"{name} must be an integer") from exc
    if not minimum <= value <= maximum:
        raise ValueError(f"{name} must be between {minimum} and {maximum}")
    return value


def validate_backup_destination() -> Path:
    """Require an existing writable parent so a missing volume is not auto-created."""
    raw = os.getenv("GUARDIAN_BACKUP_DIR", "").strip()
    if not raw:
        raise RuntimeError("Set GUARDIAN_BACKUP_DIR to a persistent protected volume path")
    destination = Path(raw).expanduser()
    parent = destination.parent
    if destination.is_symlink() or parent.is_symlink():
        raise RuntimeError("Backup destination and its parent must not be symbolic links")
    if not parent.exists() or not parent.is_dir():
        raise RuntimeError("Backup volume parent is missing; mount persistent storage before starting")
    if not os.access(parent, os.W_OK | os.X_OK):
        raise RuntimeError("Backup volume parent is not writable")
    if destination.exists() and not destination.is_dir():
        raise RuntimeError("GUARDIAN_BACKUP_DIR exists but is not a directory")
    return destination


def scheduler_settings() -> dict[str, Any]:
    """Validate explicit opt-in and conservative bounded schedule settings."""
    if os.getenv("GUARDIAN_BACKUP_SCHEDULER_ENABLED", "false").strip().lower() != "true":
        raise RuntimeError(
            "Backup scheduler is disabled; set GUARDIAN_BACKUP_SCHEDULER_ENABLED=true to opt in"
        )
    if not os.getenv("GUARDIAN_DATABASE_URL", "").strip():
        raise RuntimeError("GUARDIAN_DATABASE_URL is required")
    validate_backup_destination()
    return {
        "interval_hours": _bounded_int("GUARDIAN_BACKUP_INTERVAL_HOURS", 24, 1, 720),
        "retention_days": _bounded_int("GUARDIAN_BACKUP_RETENTION_DAYS", 30, 1, 3650),
        "retry_minutes": _bounded_int("GUARDIAN_BACKUP_RETRY_MINUTES", 15, 1, 1440),
    }


def run_backup_cycle(*, retention_days: int) -> dict[str, Any]:
    """Create and verify a backup first; prune only after successful creation."""
    manifest = create_backup()
    removed = prune_backups(retention_days=retention_days)
    return {"backup": manifest, "pruned": removed}


def run_scheduler(*, interval_hours: int, retention_days: int, retry_minutes: int) -> None:
    """Run immediately, then at the configured interval; retry failures safely."""
    while True:
        try:
            result = run_backup_cycle(retention_days=retention_days)
            logger.info(
                "Guardian backup verified: file=%s size_bytes=%s pruned=%s",
                result["backup"].get("file"), result["backup"].get("size_bytes"),
                len(result["pruned"]),
            )
            delay = interval_hours * 3600
        except Exception:
            logger.exception("Guardian scheduled backup failed; keeping existing archives")
            delay = retry_minutes * 60
        time.sleep(delay)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Optional Guardian backup scheduler")
    parser.add_argument("--once", action="store_true", help="create one backup cycle and exit")
    args = parser.parse_args(argv)
    logging.basicConfig(level=os.getenv("GUARDIAN_LOG_LEVEL", "INFO"))
    if args.once:
        retention = _bounded_int("GUARDIAN_BACKUP_RETENTION_DAYS", 30, 1, 3650)
        if not os.getenv("GUARDIAN_DATABASE_URL", "").strip():
            raise SystemExit("GUARDIAN_DATABASE_URL is required")
        try:
            validate_backup_destination()
        except RuntimeError as exc:
            raise SystemExit(str(exc)) from exc
        print(json.dumps(run_backup_cycle(retention_days=retention), indent=2))
        return 0
    try:
        settings = scheduler_settings()
    except (RuntimeError, ValueError) as exc:
        raise SystemExit(str(exc)) from exc
    logger.info(
        "Guardian backup scheduler started: interval_hours=%s retention_days=%s",
        settings["interval_hours"], settings["retention_days"],
    )
    run_scheduler(**settings)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
