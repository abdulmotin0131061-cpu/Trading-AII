import os
import unittest
from unittest.mock import patch

from guardian import backup_scheduler


class BackupSchedulerTests(unittest.TestCase):
    def setUp(self):
        self.env = patch.dict(os.environ, {
            "GUARDIAN_BACKUP_SCHEDULER_ENABLED": "true",
            "GUARDIAN_DATABASE_URL": "postgresql://guardian:secret@localhost/db",
            "GUARDIAN_BACKUP_DIR": "/tmp/guardian-backups",
            "GUARDIAN_BACKUP_INTERVAL_HOURS": "12",
            "GUARDIAN_BACKUP_RETENTION_DAYS": "45",
            "GUARDIAN_BACKUP_RETRY_MINUTES": "10",
        }, clear=True)
        self.env.start()

    def tearDown(self):
        self.env.stop()

    def test_scheduler_requires_explicit_opt_in(self):
        os.environ["GUARDIAN_BACKUP_SCHEDULER_ENABLED"] = "false"
        with self.assertRaises(RuntimeError):
            backup_scheduler.scheduler_settings()

    def test_scheduler_requires_database_and_persistent_destination(self):
        os.environ.pop("GUARDIAN_DATABASE_URL")
        with self.assertRaises(RuntimeError):
            backup_scheduler.scheduler_settings()
        os.environ["GUARDIAN_DATABASE_URL"] = "postgresql://guardian:secret@localhost/db"
        os.environ.pop("GUARDIAN_BACKUP_DIR")
        with self.assertRaises(RuntimeError):
            backup_scheduler.scheduler_settings()


    def test_scheduler_rejects_missing_volume_parent(self):
        os.environ["GUARDIAN_BACKUP_DIR"] = "/path/that/does/not/exist/guardian-backups"
        with self.assertRaisesRegex(RuntimeError, "volume parent is missing"):
            backup_scheduler.scheduler_settings()

    def test_scheduler_rejects_symlink_destination(self):
        import tempfile
        from pathlib import Path
        with tempfile.TemporaryDirectory() as folder, tempfile.TemporaryDirectory() as target:
            link = Path(folder) / "backup-link"
            try:
                link.symlink_to(target, target_is_directory=True)
            except (OSError, NotImplementedError):
                self.skipTest("symbolic links are unavailable")
            os.environ["GUARDIAN_BACKUP_DIR"] = str(link)
            with self.assertRaisesRegex(RuntimeError, "symbolic links"):
                backup_scheduler.validate_backup_destination()

    def test_settings_are_bounded_and_loaded(self):
        self.assertEqual(
            backup_scheduler.scheduler_settings(),
            {"interval_hours": 12, "retention_days": 45, "retry_minutes": 10},
        )
        os.environ["GUARDIAN_BACKUP_INTERVAL_HOURS"] = "0"
        with self.assertRaises(ValueError):
            backup_scheduler.scheduler_settings()

    @patch("guardian.backup_scheduler.prune_backups", return_value=["old.dump"])
    @patch("guardian.backup_scheduler.create_backup", return_value={"file": "new.dump"})
    def test_backup_cycle_creates_before_pruning(self, create, prune):
        result = backup_scheduler.run_backup_cycle(retention_days=30)
        create.assert_called_once_with()
        prune.assert_called_once_with(retention_days=30)
        self.assertEqual(result, {"backup": {"file": "new.dump"}, "pruned": ["old.dump"]})

    @patch("guardian.backup_scheduler.prune_backups")
    @patch("guardian.backup_scheduler.create_backup", side_effect=RuntimeError("dump failed"))
    def test_failed_backup_never_prunes_existing_archives(self, create, prune):
        with self.assertRaises(RuntimeError):
            backup_scheduler.run_backup_cycle(retention_days=30)
        prune.assert_not_called()

    @patch("guardian.backup_scheduler.time.sleep", side_effect=KeyboardInterrupt)
    @patch("guardian.backup_scheduler.run_backup_cycle", return_value={"backup": {"file": "x"}, "pruned": []})
    def test_scheduler_runs_immediately_then_waits_interval(self, cycle, sleep):
        with self.assertRaises(KeyboardInterrupt):
            backup_scheduler.run_scheduler(interval_hours=24, retention_days=30, retry_minutes=15)
        cycle.assert_called_once_with(retention_days=30)
        sleep.assert_called_once_with(24 * 3600)


if __name__ == "__main__":
    unittest.main()
