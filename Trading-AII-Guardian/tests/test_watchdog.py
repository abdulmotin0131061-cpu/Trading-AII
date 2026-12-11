import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

from guardian import watchdog


class WatchdogTests(unittest.TestCase):
    def test_missing_heartbeat_is_missing(self):
        result = watchdog.evaluate_heartbeat(None, datetime.now(timezone.utc), 180)
        self.assertEqual(result["status"], "missing")

    def test_fresh_heartbeat_is_healthy(self):
        now = datetime.now(timezone.utc)
        result = watchdog.evaluate_heartbeat((now - timedelta(seconds=20)).isoformat(), now, 180)
        self.assertEqual(result["status"], "ok")
        self.assertLessEqual(result["age_seconds"], 20)

    def test_stale_heartbeat_is_detected(self):
        now = datetime.now(timezone.utc)
        result = watchdog.evaluate_heartbeat((now - timedelta(seconds=240)).isoformat(), now, 180)
        self.assertEqual(result["status"], "stale")

    def test_invalid_heartbeat_is_not_treated_as_healthy(self):
        result = watchdog.evaluate_heartbeat("not-a-date", datetime.now(timezone.utc), 180)
        self.assertEqual(result["status"], "invalid")

    def test_future_heartbeat_flags_clock_skew(self):
        now = datetime.now(timezone.utc)
        result = watchdog.evaluate_heartbeat((now + timedelta(minutes=2)).isoformat(), now, 180)
        self.assertEqual(result["status"], "clock_skew")

    def test_outage_alert_is_deduplicated_until_recovery(self):
        with patch.object(watchdog, "check_worker_heartbeat", return_value={"status": "stale", "age_seconds": 300}), \
             patch.object(watchdog, "get_runtime_state", return_value="healthy"), \
             patch.object(watchdog, "send_telegram", return_value=True) as send, \
             patch.object(watchdog, "set_runtime_state") as save:
            watchdog.watchdog_once()
        send.assert_called_once()
        self.assertIn(unittest.mock.call("watchdog_worker_state", "unhealthy"), save.call_args_list)

    def test_recovery_notifies_once_and_marks_healthy(self):
        with patch.object(watchdog, "check_worker_heartbeat", return_value={"status": "ok", "age_seconds": 2}), \
             patch.object(watchdog, "get_runtime_state", return_value="unhealthy"), \
             patch.object(watchdog, "send_telegram", return_value=True) as send, \
             patch.object(watchdog, "set_runtime_state") as save:
            watchdog.watchdog_once()
        send.assert_called_once()
        save.assert_called_once_with("watchdog_worker_state", "healthy")


if __name__ == "__main__":
    unittest.main()
