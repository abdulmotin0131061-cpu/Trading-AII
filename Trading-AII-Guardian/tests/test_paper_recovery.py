import unittest
from unittest.mock import MagicMock, patch

from guardian.audit_store import pending_paper_trace_events


class PendingPaperTraceRecoveryTests(unittest.TestCase):
    @patch("guardian.audit_store._connect")
    def test_fetches_only_unledgered_correlated_outcome_pairs(self, connect):
        decision = {"component": "decision.final", "trace_id": "t"}
        outcome = {"component": "outcome.verification", "trace_id": "t"}
        connection = MagicMock()
        connection.__enter__.return_value = connection
        connection.execute.return_value.fetchall.return_value = [(decision, outcome)]
        connect.return_value = connection

        events = pending_paper_trace_events(limit=25)

        self.assertEqual(events, [decision, outcome])
        query, params = connection.execute.call_args.args
        self.assertIn("NOT EXISTS", query)
        self.assertIn("guardian_paper_observations", query)
        self.assertIn("candidate.component='decision.final'", query)
        self.assertIn("DISTINCT ON (trace_id)", query)
        self.assertIn("JOIN LATERAL", query)
        self.assertNotIn("occurred_at >=", query)
        self.assertEqual(params, (25,))

    def test_rejects_unbounded_or_zero_batch_sizes(self):
        for limit in (0, -1, 20_001):
            with self.subTest(limit=limit), self.assertRaises(ValueError):
                pending_paper_trace_events(limit=limit)

    @patch("guardian.audit_store._connect")
    def test_ignores_non_object_payloads(self, connect):
        connection = MagicMock()
        connection.__enter__.return_value = connection
        connection.execute.return_value.fetchall.return_value = [(None, {"component": "outcome.verification"})]
        connect.return_value = connection
        self.assertEqual(
            pending_paper_trace_events(),
            [{"component": "outcome.verification"}],
        )


if __name__ == "__main__":
    unittest.main()
