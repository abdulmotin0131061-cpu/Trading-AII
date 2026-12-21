"""Verified logical backups for the Guardian-owned PostgreSQL database.

Backups never target the source trading database. Restore is deliberately not
automated: an operator must inspect and restore into a separate target.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import tempfile
from urllib.parse import parse_qs, unquote, urlparse
from datetime import datetime, timezone, timedelta
from pathlib import Path
from typing import Any

from .config import settings

FORMAT_VERSION = 1


def _backup_dir() -> Path:
    raw = os.getenv("GUARDIAN_BACKUP_DIR", "./guardian-backups")
    return Path(os.path.abspath(Path(raw).expanduser()))


def _database_url() -> str:
    value = settings.audit_database_url
    if not value:
        raise RuntimeError("GUARDIAN_DATABASE_URL is not configured")
    return value


def _pg_environment() -> dict[str, str]:
    # Keep credentials out of process arguments and logs.
    parsed = urlparse(_database_url())
    if parsed.scheme not in {"postgres", "postgresql"}:
        raise ValueError("GUARDIAN_DATABASE_URL must be a PostgreSQL URL")
    env = os.environ.copy()
    env.update({
        "PGHOST": parsed.hostname or "localhost",
        "PGPORT": str(parsed.port or 5432),
        "PGDATABASE": unquote(parsed.path.lstrip("/")),
        "PGCONNECT_TIMEOUT": "10",
    })
    if parsed.username is not None:
        env["PGUSER"] = unquote(parsed.username)
    else:
        env.pop("PGUSER", None)
    if parsed.password is not None:
        env["PGPASSWORD"] = unquote(parsed.password)
    else:
        env.pop("PGPASSWORD", None)
    query = parse_qs(parsed.query)
    if query.get("sslmode"):
        env["PGSSLMODE"] = query["sslmode"][-1]
    return env


def _run(command: list[str], *, env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
    return subprocess.run(command, check=True, capture_output=True, text=True,
                          timeout=3600, env=env)


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def create_backup(*, now: datetime | None = None) -> dict[str, Any]:
    """Create a custom-format dump and verify it with pg_restore --list."""
    if shutil.which("pg_dump") is None or shutil.which("pg_restore") is None:
        raise RuntimeError("pg_dump and pg_restore must be installed")
    stamp = now or datetime.now(timezone.utc)
    if stamp.tzinfo is None or stamp.utcoffset() is None:
        raise ValueError("backup timestamp must be timezone-aware")
    root = _backup_dir()
    if root.is_symlink():
        raise ValueError("backup directory must not be a symbolic link")
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    try:
        root.chmod(0o700)
    except OSError:
        pass
    name = f"guardian-{stamp.astimezone(timezone.utc):%Y%m%dT%H%M%SZ}.dump"
    final_path = root / name
    if final_path.exists():
        raise FileExistsError("backup already exists for this timestamp")
    fd, temporary_name = tempfile.mkstemp(prefix=".guardian-", suffix=".dump.tmp", dir=root)
    os.close(fd)
    temporary = Path(temporary_name)
    env = _pg_environment()
    try:
        _run(["pg_dump", "--format=custom", "--no-owner", "--no-acl",
              "--file", str(temporary)], env=env)
        if not temporary.is_file() or temporary.stat().st_size <= 0:
            raise RuntimeError("pg_dump produced an empty backup")
        try:
            temporary.chmod(0o600)
        except OSError:
            pass
        listing = _run(["pg_restore", "--list", str(temporary)])
        if not listing.stdout.strip():
            raise RuntimeError("pg_restore could not verify backup contents")
        digest = _sha256(temporary)
        os.replace(temporary, final_path)
        try:
            final_path.chmod(0o600)
        except OSError:
            pass
        manifest = {
            "format_version": FORMAT_VERSION,
            "created_at": stamp.astimezone(timezone.utc).isoformat(),
            "file": name,
            "size_bytes": final_path.stat().st_size,
            "sha256": digest,
            "verification": "pg_restore_list_passed",
            "database_role": "guardian_only",
        }
        manifest_path = final_path.with_suffix(".json")
        fd_manifest, manifest_tmp_name = tempfile.mkstemp(
            prefix=".guardian-manifest-", suffix=".json.tmp", dir=root
        )
        manifest_tmp = Path(manifest_tmp_name)
        try:
            with os.fdopen(fd_manifest, "w", encoding="utf-8") as stream:
                stream.write(json.dumps(manifest, indent=2) + "\n")
                stream.flush()
                os.fsync(stream.fileno())
            manifest_tmp.chmod(0o600)
            os.replace(manifest_tmp, manifest_path)
            try:
                manifest_path.chmod(0o600)
            except OSError:
                pass
        except Exception:
            manifest_tmp.unlink(missing_ok=True)
            final_path.unlink(missing_ok=True)
            raise
        return manifest
    finally:
        temporary.unlink(missing_ok=True)


def verify_backup(path: str | Path) -> dict[str, Any]:
    """Verify file hash against adjacent manifest and inspect PostgreSQL archive."""
    archive = Path(os.path.abspath(Path(path).expanduser()))
    manifest_path = archive.with_suffix(".json")
    if archive.is_symlink() or manifest_path.is_symlink():
        raise ValueError("backup archive and manifest must not be symbolic links")
    if not archive.is_file() or not manifest_path.is_file():
        raise FileNotFoundError("backup archive or its manifest is missing")
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    if not isinstance(manifest, dict):
        raise ValueError("backup manifest must be a JSON object")
    if manifest.get("format_version") != FORMAT_VERSION:
        raise ValueError("unsupported backup manifest version")
    if manifest.get("file") != archive.name:
        raise ValueError("backup manifest filename mismatch")
    if manifest.get("database_role") != "guardian_only":
        raise ValueError("backup manifest is not marked as Guardian-only")
    if manifest.get("verification") != "pg_restore_list_passed":
        raise ValueError("backup manifest does not record archive verification")
    created_at = datetime.fromisoformat(str(manifest.get("created_at", "")))
    if created_at.tzinfo is None or created_at.utcoffset() is None:
        raise ValueError("backup manifest timestamp must be timezone-aware")
    digest = str(manifest.get("sha256", ""))
    if len(digest) != 64 or any(char not in "0123456789abcdef" for char in digest.lower()):
        raise ValueError("backup manifest SHA-256 is malformed")
    if manifest.get("size_bytes") != archive.stat().st_size:
        raise ValueError("backup size mismatch")
    actual = _sha256(archive)
    if actual != manifest.get("sha256"):
        raise ValueError("backup SHA-256 mismatch")
    if shutil.which("pg_restore") is None:
        raise RuntimeError("pg_restore must be installed")
    listing = _run(["pg_restore", "--list", str(archive)])
    if not listing.stdout.strip():
        raise RuntimeError("backup archive has no readable entries")
    return {**manifest, "verification": "sha256_and_pg_restore_list_passed"}


def prune_backups(*, retention_days: int = 30, now: datetime | None = None) -> list[str]:
    """Remove only verified Guardian backup pairs older than retention."""
    if not 1 <= retention_days <= 3650:
        raise ValueError("retention_days must be between 1 and 3650")
    stamp = now or datetime.now(timezone.utc)
    if stamp.tzinfo is None or stamp.utcoffset() is None:
        raise ValueError("retention timestamp must be timezone-aware")
    cutoff = stamp.astimezone(timezone.utc) - timedelta(days=retention_days)
    removed: list[str] = []
    root = _backup_dir()
    if root.is_symlink() or not root.exists() or not root.is_dir():
        return removed
    for archive in sorted(root.glob("guardian-*.dump")):
        manifest_path = archive.with_suffix(".json")
        if archive.is_symlink() or manifest_path.is_symlink():
            continue
        try:
            verified = verify_backup(archive)
            created = datetime.fromisoformat(verified["created_at"])
            if created.tzinfo is None or created.astimezone(timezone.utc) >= cutoff:
                continue
            # Recheck immediately before deletion; symlink swaps are never followed.
            if archive.is_symlink() or manifest_path.is_symlink():
                continue
            manifest_path.unlink()
            archive.unlink()
            removed.append(archive.name)
        except (OSError, ValueError, RuntimeError, json.JSONDecodeError):
            # Never delete a corrupt/unverifiable archive automatically.
            continue
    return removed


def main() -> int:
    parser = argparse.ArgumentParser(description="Guardian database backup tools")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("create")
    verify = sub.add_parser("verify")
    verify.add_argument("archive")
    prune = sub.add_parser("prune")
    prune.add_argument("--retention-days", type=int, default=30)
    args = parser.parse_args()
    if args.command == "create":
        print(json.dumps(create_backup(), indent=2))
    elif args.command == "verify":
        print(json.dumps(verify_backup(args.archive), indent=2))
    elif args.command == "prune":
        print(json.dumps({"removed": prune_backups(retention_days=args.retention_days)}, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
