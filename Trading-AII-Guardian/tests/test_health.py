import unittest
from types import SimpleNamespace
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

from guardian import health


class FakeConnection:
    def __init__(self, row):
        self.row = row

    def execute(self, query):
        return self

    def fetchone(self):
        return self.row


class HealthTests(unittest.TestCase):

    def test_backup_storage_disabled_is_not_configured(self):
        with patch.dict("os.environ", {"GUARDIAN_BACKUP_SCHEDULER_ENABLED": "false"}, clear=True):
            result = health._backup_storage_health()
        self.assertEqual(result["status"], "not_configured")

    def test_enabled_backup_storage_missing_path_is_error(self):
        with patch.dict("os.environ", {
            "GUARDIAN_BACKUP_SCHEDULER_ENABLED": "true",
            "GUARDIAN_BACKUP_DIR": "/path/that/does/not/exist/guardian",
        }, clear=True):
            result = health._backup_storage_health()
        self.assertEqual(result["status"], "error")

    def test_enabled_backup_storage_rejects_symlink_directory(self):
        import tempfile
        with tempfile.TemporaryDirectory() as folder, tempfile.TemporaryDirectory() as target:
            link = __import__("pathlib").Path(folder) / "backup-link"
            try:
                link.symlink_to(target, target_is_directory=True)
            except (OSError, NotImplementedError):
                self.skipTest("symbolic links are unavailable")
            with patch.dict("os.environ", {
                "GUARDIAN_BACKUP_SCHEDULER_ENABLED": "true",
                "GUARDIAN_BACKUP_DIR": str(link),
            }, clear=True):
                result = health._backup_storage_health()
            self.assertEqual(result["status"], "error")
            self.assertIn("symbolic link", result["reason"])

    def test_enabled_backup_storage_reports_non_durable_mount_caveat(self):
        import tempfile
        with tempfile.TemporaryDirectory() as folder, \
             patch.dict("os.environ", {
                 "GUARDIAN_BACKUP_SCHEDULER_ENABLED": "true",
                 "GUARDIAN_BACKUP_DIR": folder,
             }, clear=True), \
             patch.object(health.shutil, "disk_usage", return_value=SimpleNamespace(
                 free=50, total=100
             )):
            result = health._backup_storage_health()
        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["free_percent"], 50.0)
        self.assertEqual(result["durability"], "not_verifiable")

    def test_market_data_staleness_is_detected(self):
        now = datetime.now(timezone.utc)
        conn = FakeConnection((now - timedelta(minutes=20), 0, 4))
        with patch.object(health, "settings", SimpleNamespace(market_data_stale_seconds=300)):
            result = health._market_data_health(conn, now)
        self.assertEqual(result["status"], "stale")
        self.assertEqual(result["events_last_hour"], 4)

    def test_no_market_data_is_unknown_not_false_success(self):
        now = datetime.now(timezone.utc)
        result = health._market_data_health(FakeConnection((None, 0, 0)), now)
        self.assertEqual(result["status"], "unknown")

    def test_clock_skew_is_compared_with_database_time(self):
        now = datetime.now(timezone.utc)
        database_time = now - timedelta(seconds=8)
        result = health._clock_health(FakeConnection((database_time,)), now)
        self.assertEqual(result["status"], "warning")
        self.assertAlmostEqual(result["system_database_clock_offset_seconds"], 8, delta=0.1)

    def test_network_health_reports_provider_and_optional_telegram(self):
        with patch.object(health, "settings", SimpleNamespace(market_data_host="api.twelvedata.com")), \
             patch.object(health, "_tcp_probe", side_effect=[
                 {"status": "ok", "host": "api.twelvedata.com"},
                 {"status": "error", "host": "api.telegram.org"},
             ]), \
             patch.dict("os.environ", {"GUARDIAN_TELEGRAM_BOT_TOKEN": "test-token"}):
            result = health._network_health()
        self.assertEqual(result["status"], "warning")
        self.assertEqual(result["checks"]["telegram_api"]["status"], "error")

    def test_trace_writer_failure_is_exposed_in_health_report(self):
        settings = SimpleNamespace(audit_database_url="", source_readonly_database_url="")
        with patch.object(health, "settings", settings), \
             patch("guardian.trace.get_trace_writer_health", return_value={
                 "status": "error", "worker_alive": False, "queue_size": 12,
             }):
            report = health.check_health()
        self.assertEqual(report["checks"]["trace_writer"]["status"], "error")
        self.assertEqual(report["checks"]["audit_database"]["status"], "not_configured")

    def test_trace_writer_failure_becomes_critical_finding(self):
        findings = health.health_findings({
            "checked_at": "2026-12-01T00:00:00+00:00",
            "checks": {"trace_writer": {"status": "error", "worker_alive": False}},
        })
        self.assertEqual(len(findings), 1)
        self.assertEqual(findings[0]["severity"], "critical")

    def test_health_warning_becomes_evidence_based_issue(self):
        result = health.health_findings({
            "checked_at": "2026-12-01T00:00:00+00:00",
            "checks": {"market_data": {"status": "warning", "error_events_last_hour": 2}},
        })
        self.assertEqual(len(result), 1)
        self.assertEqual(result[0]["severity"], "warning")
        self.assertEqual(result[0]["evidence"]["health_checked_at"], "2026-12-01T00:00:00+00:00")


    def test_health_finding_does_not_fabricate_market_event_timestamp(self):
        findings = health.health_findings({
            "checked_at": "2026-12-11T00:00:00+00:00",
            "checks": {"market_data": {"status": "stale", "age_seconds": 900}},
        })
        self.assertEqual(len(findings), 1)
        self.assertNotIn("latest_event_at", findings[0]["evidence"])
        self.assertEqual(findings[0]["evidence"]["age_seconds"], 900)

    def test_source_schema_missing_columns_is_warning(self):
        class Cursor:
            def __init__(self, row=None, rows=None):
                self.row, self.rows = row, rows or []
            def __enter__(self): return self
            def __exit__(self, *args): return False
            def execute(self, query, params=None):
                if "SHOW transaction_read_only" in query:
                    self.row = ("on",)
                elif "information_schema.columns" in query:
                    self.rows = [("id",), ("status",), ("result",)]
                else:
                    self.row = (1,)
                return self
            def fetchone(self): return self.row
            def fetchall(self): return self.rows
        class Connection:
            def __enter__(self): return self
            def __exit__(self, *args): return False
            def transaction(self): return self
            def execute(self, query, params=None):
                cursor = Cursor()
                cursor.execute(query, params)
                return cursor
        class Psycopg:
            @staticmethod
            def connect(*args, **kwargs): return Connection()
        with patch.object(health, "settings", SimpleNamespace(source_readonly_database_url="postgresql://readonly")):
            with patch.dict("sys.modules", {"psycopg": Psycopg}):
                result = health._source_database_health()
        self.assertEqual(result["status"], "warning")
        self.assertIn("updated_at", result["missing_trade_columns"])


if __name__ == "__main__":
    unittest.main()
