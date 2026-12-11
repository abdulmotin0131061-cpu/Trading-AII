import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from guardian import backup


class BackupTests(unittest.TestCase):
    def test_verify_checks_manifest_hash_and_size(self):
        with tempfile.TemporaryDirectory() as folder:
            archive = Path(folder) / "guardian-test.dump"
            archive.write_bytes(b"fake archive bytes")
            manifest = {
                "format_version": backup.FORMAT_VERSION,
                "file": archive.name,
                "size_bytes": archive.stat().st_size,
                "sha256": hashlib.sha256(archive.read_bytes()).hexdigest(),
                "created_at": "2026-01-01T00:00:00+00:00",
                "database_role": "guardian_only",
                "verification": "pg_restore_list_passed",
            }
            archive.with_suffix(".json").write_text(json.dumps(manifest))
            with patch.object(backup.shutil, "which", return_value="/usr/bin/pg_restore"), \
                 patch.object(backup, "_run") as run:
                run.return_value.stdout = "TABLE DATA public guardian_trace_events"
                result = backup.verify_backup(archive)
            self.assertEqual(result["verification"], "sha256_and_pg_restore_list_passed")

    def test_tampered_archive_is_rejected_before_pg_restore(self):
        with tempfile.TemporaryDirectory() as folder:
            archive = Path(folder) / "guardian-test.dump"
            archive.write_bytes(b"original")
            manifest = {
                "format_version": backup.FORMAT_VERSION,
                "file": archive.name,
                "size_bytes": archive.stat().st_size,
                "sha256": hashlib.sha256(b"original").hexdigest(),
                "created_at": "2026-01-01T00:00:00+00:00",
            }
            manifest["database_role"] = "guardian_only"
            manifest["verification"] = "pg_restore_list_passed"
            archive.with_suffix(".json").write_text(json.dumps(manifest))
            archive.write_bytes(b"tampered")
            with self.assertRaisesRegex(ValueError, "size mismatch|SHA-256 mismatch"):
                backup.verify_backup(archive)

    def test_prune_removes_old_verified_and_keeps_recent(self):
        with tempfile.TemporaryDirectory() as folder:
            recent = Path(folder) / "guardian-20261210T000000Z.dump"
            recent.write_bytes(b"recent")
            old = Path(folder) / "guardian-20250101T000000Z.dump"
            old.write_bytes(b"old")
            recent.with_suffix(".json").write_text("{}")
            old.with_suffix(".json").write_text("{}")
            with patch.object(backup, "_backup_dir", return_value=Path(folder)), \
                 patch.object(backup, "verify_backup", side_effect=[
                     {"created_at": "2025-01-01T00:00:00+00:00"},
                     {"created_at": "2026-12-10T00:00:00+00:00"},
                 ]):
                removed = backup.prune_backups(
                    retention_days=30, now=__import__("datetime").datetime.fromisoformat("2026-12-11T00:00:00+00:00")
                )
            self.assertEqual(removed, [old.name])
            self.assertTrue(recent.exists())
            self.assertFalse(old.exists())


    def test_create_backup_uses_guardian_database_and_writes_manifest(self):
        from datetime import datetime, timezone
        with tempfile.TemporaryDirectory() as folder:
            def fake_run(command, *, env=None):
                if command[0] == "pg_dump":
                    Path(command[command.index("--file") + 1]).write_bytes(b"postgres custom archive")
                    return type("Result", (), {"stdout": ""})()
                return type("Result", (), {"stdout": "TABLE DATA public guardian_trace_events"})()
            with patch.object(backup, "_backup_dir", return_value=Path(folder)), \
                 patch.object(backup, "_pg_environment", return_value={"PGDATABASE": "guardian_db"}), \
                 patch.object(backup.shutil, "which", return_value="/usr/bin/tool"), \
                 patch.object(backup, "_run", side_effect=fake_run) as run:
                manifest = backup.create_backup(
                    now=datetime.fromisoformat("2026-12-11T10:00:00+00:00")
                )
            archive = Path(folder) / manifest["file"]
            self.assertTrue(archive.exists())
            self.assertTrue(archive.with_suffix(".json").exists())
            self.assertEqual(manifest["database_role"], "guardian_only")
            self.assertNotIn("postgres://", repr(run.call_args_list))

    def test_create_backup_rejects_naive_timestamp(self):
        from datetime import datetime
        with patch.object(backup.shutil, "which", return_value="/usr/bin/tool"):
            with self.assertRaisesRegex(ValueError, "timezone-aware"):
                backup.create_backup(now=datetime(2026, 12, 11))


    def test_verify_rejects_naive_manifest_timestamp_and_malformed_digest(self):
        with tempfile.TemporaryDirectory() as folder:
            archive = Path(folder) / "guardian-test.dump"
            archive.write_bytes(b"archive")
            manifest = {
                "format_version": backup.FORMAT_VERSION,
                "file": archive.name,
                "size_bytes": archive.stat().st_size,
                "sha256": hashlib.sha256(b"archive").hexdigest(),
                "created_at": "2026-01-01T00:00:00",
                "database_role": "guardian_only",
                "verification": "pg_restore_list_passed",
            }
            manifest_path = archive.with_suffix(".json")
            manifest_path.write_text(json.dumps(manifest))
            with self.assertRaisesRegex(ValueError, "timezone-aware"):
                backup.verify_backup(archive)
            manifest["created_at"] = "2026-01-01T00:00:00+00:00"
            manifest["sha256"] = "bad"
            manifest_path.write_text(json.dumps(manifest))
            with self.assertRaisesRegex(ValueError, "SHA-256 is malformed"):
                backup.verify_backup(archive)

    def test_verify_rejects_symbolic_link_archive(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            target = root / "real.dump"
            target.write_bytes(b"archive")
            link = root / "guardian-link.dump"
            try:
                link.symlink_to(target)
            except (OSError, NotImplementedError):
                self.skipTest("symbolic links are unavailable")
            with self.assertRaisesRegex(ValueError, "symbolic links"):
                backup.verify_backup(link)

    def test_retention_bounds(self):
        with self.assertRaises(ValueError):
            backup.prune_backups(retention_days=0)


if __name__ == "__main__":
    unittest.main()
