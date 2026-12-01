import json
import unittest
from datetime import datetime, timezone
from unittest.mock import patch

from guardian import reports


class DailyReportTests(unittest.TestCase):
    def test_purpose_inventory_summary_is_json_serializable(self):
        summary = reports._purpose_inventory_summary((
            "owner/repo", "main", "main.py", "commit-1",
            {
                "function_count": 1, "dependency_edge_count": 0,
                "functions": [{"runtime_observation": "OBSERVED"}],
            },
            datetime(2026, 12, 1, tzinfo=timezone.utc),
        ))
        encoded = json.dumps(summary)
        self.assertIn("2026-12-01", encoded)
        self.assertEqual(summary["runtime_observed_count"], 1)
    def test_daily_report_includes_trace_writer_backlog_and_dropped_events(self):
        report = {
            "date": "2026-12-01",
            "signals_created": 12,
            "verified_trades": 10,
            "unverified_signals": 2,
            "verified_outcomes": {"wins": 6, "losses": 4, "draws": 0},
            "verified_win_rate_percent": 60.0,
            "issue_counts": [],
            "top_errors": [],
            "trading_performance": {},
            "purpose_inventories": [{
                "source_path": "main.py", "function_count": 80,
                "runtime_observed_count": 22, "not_seen_in_window_count": 58,
            }],
            "latest_system_health": {
                "status": "warning",
                "checks": {
                    "trace_writer": {
                        "status": "warning", "queue_size": 1800,
                        "queue_capacity": 2000, "dropped_events": 3,
                    }
                },
            },
            "improvement_suggestions": [],
            "tomorrow_monitoring_plan": [],
        }
        with patch.object(reports, "send_telegram", return_value=False) as send:
            self.assertFalse(reports.send_daily_report(report))
        message = send.call_args.args[0]
        self.assertIn("Trace writer: warning", message)
        self.assertIn("queue 1800/2000", message)
        self.assertIn("dropped 3", message)
        self.assertIn("main.py", message)
        self.assertIn("80", message)
        self.assertIn("22", message)


if __name__ == "__main__":
    unittest.main()
