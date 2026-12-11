import unittest
from unittest.mock import MagicMock, patch
from datetime import datetime, timezone

from guardian import memory, issue_commands
from guardian.issue_tracker import record_issue


class MemoryTests(unittest.TestCase):
    def test_metadata_is_allowlisted_and_bounded(self):
        safe = memory._safe_metadata({
            "component": "indicator.rsi", "severity": "warning",
            "raw_candles": "PRIVATE DATA", "api_key": "secret",
            "symptom": "x" * 500, "accuracy_percent": 63.5, "private_blob": "do not store",
        })
        self.assertEqual(safe["component"], "indicator.rsi")
        self.assertNotIn("raw_candles", safe)
        self.assertNotIn("api_key", safe)
        self.assertEqual(len(safe["symptom"]), 240)
        self.assertEqual(safe["accuracy_percent"], 63.5)
        self.assertNotIn("private_blob", safe)

    def test_record_memory_event_is_idempotent(self):
        conn = MagicMock()
        conn.execute.return_value.fetchone.return_value = (1,)
        manager = MagicMock()
        manager.__enter__.return_value = conn
        manager.__exit__.return_value = False
        with patch.object(memory, "_connect", return_value=manager):
            saved = memory.record_memory_event(
                issue_id="guardian-" + "a" * 24,
                fingerprint="a" * 24, event_kind="issue_observed",
                event_key="observed:one",
                metadata={"component": "data.api", "api_key": "never-store"},
            )
        self.assertTrue(saved)
        self.assertNotIn("api_key", str(conn.execute.call_args.args[1][-1]))

    def test_learning_context_separates_diagnoses_decisions_and_validations(self):
        history = [
            {"event_kind": "issue_observed", "metadata": {}, "created_at": "today"},
            {"event_kind": "diagnosis_recorded",
             "metadata": {"hypothesis_summary": "API timeout", "confidence_band": "correlation_only"},
             "created_at": "yesterday"},
            {"event_kind": "proposal_decision",
             "metadata": {"decision": "rejected", "proposal_id": "guardian-proposal-abc"},
             "created_at": "yesterday"},
            {"event_kind": "validation_result",
             "metadata": {"validation_status": "completed_for_human_review",
                          "market_symbol": "EUR/USD", "sample_count": 120},
             "created_at": "yesterday"},
        ]
        with patch.object(memory, "recent_memory", return_value=history):
            context = memory.learning_context("guardian-" + "a" * 24)
        self.assertEqual(context["prior_occurrence_count"], 1)
        self.assertEqual(context["prior_diagnoses"][0]["hypothesis_summary"], "API timeout")
        self.assertEqual(context["prior_decisions"][0]["decision"], "rejected")
        self.assertEqual(context["prior_validations"][0]["sample_count"], 120)
        self.assertIn("do not prove", context["interpretation"])

    def test_rejects_unknown_event_kind(self):
        with self.assertRaises(ValueError):
            memory.record_memory_event(
                issue_id="guardian-" + "a" * 24, fingerprint="a" * 24,
                event_kind="arbitrary", event_key="x",
            )

    def test_issue_observation_is_recorded_with_deterministic_key(self):
        evidence = {"latest_event_at": "2026-12-11T00:00:00+00:00"}
        with patch("guardian.issue_tracker.upsert_issue"):
            with patch("guardian.issue_tracker.record_memory_event") as save:
                issue_id = record_issue(
                    component="indicator.rsi", symptom="invalid output",
                    title="RSI invalid", severity="warning", evidence=evidence,
                )
        self.assertTrue(issue_id.startswith("guardian-"))
        self.assertEqual(save.call_args.kwargs["event_kind"], "issue_observed")
        self.assertIn("2026-12-11T00:00:00", save.call_args.kwargs["event_key"])

    def test_memory_command_formats_history_without_claiming_root_cause(self):
        history = [
            {
                "event_kind": "issue_observed",
                "metadata": {"component": "indicator.rsi", "severity": "warning", "status": "observed"},
                "created_at": datetime(2026, 12, 11, tzinfo=timezone.utc),
            },
            {
                "event_kind": "diagnosis_recorded",
                "metadata": {"hypothesis_summary": "API timeout", "confidence_band": "correlation_only"},
                "created_at": datetime(2026, 12, 10, tzinfo=timezone.utc),
            },
            {
                "event_kind": "proposal_decision",
                "metadata": {"decision": "rejected", "proposal_id": "guardian-proposal-abc"},
                "created_at": datetime(2026, 12, 9, tzinfo=timezone.utc),
            },
            {
                "event_kind": "validation_result",
                "metadata": {"validation_status": "completed_for_human_review",
                             "market_symbol": "EUR/USD", "market_side": "BUY", "timeframe": "1min",
                             "sample_count": 90, "fold_count": 3, "accuracy_percent": 60.0},
                "created_at": datetime(2026, 12, 8, tzinfo=timezone.utc),
            },
        ]
        issue_id = "guardian-" + "b" * 24
        with patch.object(issue_commands, "recent_memory", return_value=history):
            reply = issue_commands._reply_for_command(f"/memory {issue_id}")
        self.assertIn("indicator.rsi", reply)
        self.assertIn("API timeout", reply)
        self.assertIn("User decision: rejected", reply)
        self.assertIn("samples=90", reply)
        self.assertIn("একই root cause প্রমাণ করে না", reply)

    def test_memory_command_validates_issue_id(self):
        reply = issue_commands._reply_for_command("/memory arbitrary")
        self.assertIn("ব্যবহার:", reply)


if __name__ == "__main__":
    unittest.main()
