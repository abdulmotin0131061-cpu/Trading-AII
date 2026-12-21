import unittest

from guardian.root_cause import investigate_issue


class RootCauseTests(unittest.TestCase):
    def test_identifies_first_observed_error_with_upstream_stage(self):
        events = [
            {"trace_id": "t1", "occurred_at": "2026-01-01T00:00:00Z",
             "component": "market_data", "operation": "request", "status": "ok"},
            {"trace_id": "t1", "occurred_at": "2026-01-01T00:00:01Z",
             "component": "market_data", "operation": "parse", "status": "error",
             "error": {"type": "ValueError"}},
            {"trace_id": "t1", "occurred_at": "2026-01-01T00:00:02Z",
             "component": "indicator.rsi", "operation": "calculate", "status": "error"},
        ]
        result = investigate_issue(
            {"component": "market_data", "symptom": "repeated_trace_errors"}, events
        )
        hypothesis = result["hypotheses"][0]
        self.assertIn("market_data", hypothesis["candidate"])
        self.assertEqual(hypothesis["supporting_traces"][0]["immediately_preceding_stage"]["operation"], "request")
        self.assertEqual(result["causal_status"], "NOT_PROVEN")

    def test_prior_history_is_attached_as_context_not_causal_proof(self):
        history = {"prior_occurrence_count": 4, "prior_diagnoses": [
            {"hypothesis_summary": "Earlier API timeout", "confidence_band": "correlation_only"}
        ]}
        result = investigate_issue(
            {"component": "market_data", "symptom": "repeated_trace_errors"},
            [{"component": "market_data", "status": "error"}],
            prior_context=history,
        )
        self.assertEqual(result["historical_context"], history)
        self.assertTrue(result["historical_context_is_not_causal_evidence"])
        self.assertEqual(result["causal_status"], "NOT_PROVEN")

    def test_does_not_claim_cause_without_trace_ids(self):
        result = investigate_issue(
            {"component": "market_data", "symptom": "repeated_trace_errors"},
            [{"component": "market_data", "status": "error"}],
        )
        self.assertEqual(result["hypotheses"][0]["confidence"], "insufficient_trace_linkage")

    def test_low_win_rate_compares_only_assets_with_minimum_sample(self):
        events = [
            {"component": "outcome.verification", "symbol": "EUR/USD", "outputs": {"result": "LOSS"}}
            for _ in range(5)
        ] + [
            {"component": "outcome.verification", "symbol": "GBP/USD", "outputs": {"result": "WIN"}}
            for _ in range(4)
        ]
        result = investigate_issue(
            {"component": "strategy.performance", "symptom": "low_recent_win_rate"}, events
        )
        self.assertEqual(result["hypotheses"][0]["asset_samples"][0]["symbol"], "EUR/USD")


if __name__ == "__main__":
    unittest.main()
