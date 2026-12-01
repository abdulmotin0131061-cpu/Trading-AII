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
        self.assertEqual(result[0]["evidence"]["latest_event_at"], "2026-12-01T00:00:00+00:00")


if __name__ == "__main__":
    unittest.main()
