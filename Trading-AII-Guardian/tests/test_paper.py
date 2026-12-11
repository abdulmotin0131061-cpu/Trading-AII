import unittest
from unittest.mock import MagicMock, patch

from guardian.audit_store import pending_paper_trace_events
from guardian.paper import build_paper_observation, paper_summary, sync_paper_ledger


class PaperObservationTests(unittest.TestCase):
    def setUp(self):
        self.decision = {
            "trace_id": "12345678-1234-5678-1234-567812345678", "component": "decision.final",
            "symbol": "EUR/USD", "timeframe": "1min",
            "decision": {"final_decision": "BUY"},
            "outputs": {"final": {"combined_confidence": 72.5}},
        }
        self.outcome = {
            "trace_id": "12345678-1234-5678-1234-567812345678", "component": "outcome.verification",
            "symbol": "EUR/USD", "timeframe": "1min",
            "occurred_at": "2026-12-11T08:00:00+00:00",
            "inputs": {"side": "BUY", "timeframe": "1min",
                       "entry_price": 1.1000, "exit_price": 1.1011},
            "outputs": {"result": "WIN"},
            "data_quality": {"source_trade_commit_succeeded": True},
        }

    def test_builds_virtual_buy_observation_and_gross_return(self):
        item = build_paper_observation(self.decision, self.outcome)
        self.assertEqual(item["result"], "WIN")
        self.assertEqual(item["result_integrity"], "MATCH")
        self.assertAlmostEqual(item["gross_return_percent"], 0.1, places=5)
        self.assertEqual(item["source"], "committed_source_outcome_twelve_data")

    def test_sell_return_is_direction_adjusted(self):
        self.decision["decision"]["final_decision"] = "SELL"
        self.outcome["inputs"].update({"side": "SELL", "entry_price": 1.1, "exit_price": 1.089})
        self.outcome["outputs"]["result"] = "WIN"
        item = build_paper_observation(self.decision, self.outcome)
        self.assertAlmostEqual(item["gross_return_percent"], 1.0, places=5)

    def test_mismatched_source_result_is_flagged_not_hidden(self):
        self.outcome["outputs"]["result"] = "LOSS"
        item = build_paper_observation(self.decision, self.outcome)
        self.assertEqual(item["result_integrity"], "RESULT_PRICE_MISMATCH")

    def test_uncommitted_source_outcome_is_not_counted(self):
        self.outcome["data_quality"]["source_trade_commit_succeeded"] = False
        self.assertIsNone(build_paper_observation(self.decision, self.outcome))

    def test_unmatched_trace_is_not_counted(self):
        self.outcome["trace_id"] = "87654321-4321-8765-4321-876543218765"
        self.assertIsNone(build_paper_observation(self.decision, self.outcome))

    def test_no_trade_decision_is_not_counted(self):
        self.decision["decision"]["final_decision"] = "NO_TRADE"
        self.assertIsNone(build_paper_observation(self.decision, self.outcome))

    def test_invalid_or_non_positive_prices_are_rejected(self):
        self.outcome["inputs"]["entry_price"] = 0
        self.assertIsNone(build_paper_observation(self.decision, self.outcome))
        self.outcome["inputs"]["entry_price"] = True
        self.assertIsNone(build_paper_observation(self.decision, self.outcome))

    def test_missing_or_naive_timestamp_is_rejected(self):
        self.outcome.pop("occurred_at")
        self.assertIsNone(build_paper_observation(self.decision, self.outcome))
        self.outcome["occurred_at"] = "2026-12-11T08:00:00"
        self.assertIsNone(build_paper_observation(self.decision, self.outcome))

    def test_malformed_trace_id_is_rejected(self):
        self.decision["trace_id"] = "not-a-uuid"
        self.outcome["trace_id"] = "not-a-uuid"
        self.assertIsNone(build_paper_observation(self.decision, self.outcome))

    def test_missing_symbol_or_timeframe_is_rejected(self):
        self.decision["symbol"] = ""
        self.outcome["symbol"] = ""
        self.assertIsNone(build_paper_observation(self.decision, self.outcome))

    @patch("guardian.paper._connect")
    def test_duplicate_mismatch_does_not_increment_new_mismatch_count(self, connect):
        connection = MagicMock()
        connection.__enter__.return_value = connection
        connection.execute.return_value.fetchone.return_value = None
        connect.return_value = connection
        self.outcome["outputs"]["result"] = "LOSS"
        result = sync_paper_ledger([self.decision, self.outcome])
        self.assertEqual(result["inserted"], 0)
        self.assertEqual(result["mismatches"], 0)

    @patch("guardian.paper._connect")
    def test_multiple_observations_share_one_database_transaction(self, connect):
        import copy
        connection = MagicMock()
        connection.__enter__.return_value = connection
        connection.execute.return_value.fetchone.side_effect = [
            ("12345678-1234-5678-1234-567812345678",),
            ("87654321-4321-8765-4321-876543218765",),
        ]
        connect.return_value = connection
        decision2 = copy.deepcopy(self.decision)
        outcome2 = copy.deepcopy(self.outcome)
        decision2["trace_id"] = "87654321-4321-8765-4321-876543218765"
        outcome2["trace_id"] = decision2["trace_id"]
        result = sync_paper_ledger([self.decision, self.outcome, decision2, outcome2])
        self.assertEqual(result, {"inserted": 2, "mismatches": 0, "skipped": 0})
        connect.assert_called_once_with()
        self.assertEqual(connection.execute.call_count, 2)

    @patch("guardian.paper._connect")
    def test_missing_or_invalid_pairs_do_not_open_database(self, connect):
        result = sync_paper_ledger([self.outcome])
        self.assertEqual(result, {"inserted": 0, "mismatches": 0, "skipped": 1})
        connect.assert_not_called()

    @patch("guardian.paper._connect")
    def test_database_failure_propagates_for_safe_batch_retry(self, connect):
        connection = MagicMock()
        connection.__enter__.return_value = connection
        connection.execute.side_effect = RuntimeError("temporary database failure")
        connect.return_value = connection
        with self.assertRaisesRegex(RuntimeError, "temporary database failure"):
            sync_paper_ledger([self.decision, self.outcome])

    @patch("guardian.audit_store._connect")
    def test_pending_recovery_selects_latest_event_once_per_trace(self, connect):
        connection = MagicMock()
        connection.__enter__.return_value = connection
        connection.execute.return_value.fetchall.return_value = []
        connect.return_value = connection
        self.assertEqual(pending_paper_trace_events(limit=25), [])
        query = connection.execute.call_args.args[0]
        self.assertIn("DISTINCT ON (trace_id)", query)
        self.assertIn("JOIN LATERAL", query)
        self.assertIn("ORDER BY outcome.occurred_at ASC", query)
        self.assertEqual(connection.execute.call_args.args[1], (25,))

    def test_pending_recovery_rejects_unsafe_batch_limits(self):
        for limit in (0, -1, 20001):
            with self.subTest(limit=limit), self.assertRaises(ValueError):
                pending_paper_trace_events(limit=limit)

    @patch("guardian.paper._connect")
    def test_summary_query_only_averages_integrity_matched_results(self, connect):
        connection = MagicMock()
        connection.__enter__.return_value = connection
        connection.execute.return_value.fetchone.return_value = (4, 3, 2, 1, 0, 0.25, 1)
        connection.execute.return_value.fetchall.return_value = [("EUR/USD", "1min", 3, 2, 1, 0, 0.3)]
        connect.return_value = connection
        report = paper_summary(30)
        self.assertIn("REPEATABLE READ READ ONLY", connection.execute.call_args_list[0].args[0])
        summary_query = connection.execute.call_args_list[1].args[0]
        segment_query = connection.execute.call_args_list[2].args[0]
        self.assertIn("AVG(gross_return_percent) FILTER (WHERE result_integrity='MATCH')", summary_query)
        self.assertIn("AND result_integrity='MATCH'", segment_query)
        self.assertEqual(report["total"], 4)
        self.assertEqual(report["matched_total"], 3)
        self.assertEqual(report["wins"], 2)
        self.assertEqual(report["result_price_mismatches"], 1)
        self.assertEqual(report["breakdown"][0]["symbol"], "EUR/USD")
        self.assertEqual(report["breakdown"][0]["matched_total"], 3)


if __name__ == "__main__":
    unittest.main()
