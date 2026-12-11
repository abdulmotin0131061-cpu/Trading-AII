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
            archive.with_suffix(".json").write_text(json.dumps(manifest))
            archive.write_bytes(b"tampered")
            with self.assertRaisesRegex(ValueError, "size mismatch|SHA-256 mismatch"):
                backup.verify_backup(archive)

    def test_prune_keeps_recent_and_unverified_archives(self):
        with tempfile.TemporaryDirectory() as folder:
            recent = Path(folder) / "guardian-20261210T000000Z.dump"
            recent.write_bytes(b"recent")
            old = Path(folder) / "guardian-20250101T000000Z.dump"
            old.write_bytes(b"old")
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

    def test_retention_bounds(self):
        with self.assertRaises(ValueError):
            backup.prune_backups(retention_days=0)


if __name__ == "__main__":
    unittest.main()
