import unittest

from guardian.decision_engine import DecisionConfig, evaluate_final_decision


class PureDecisionEngineTests(unittest.TestCase):
    def test_all_three_layers_weighted_and_renormalized(self):
        result = evaluate_final_decision(
            "BUY", 80,
            {"evidence_status": "MODERATE", "recent_weighted_win_rate": 70},
            {"status": "AVAILABLE", "probability": 60},
        )
        self.assertEqual(result["decision"], "BUY")
        self.assertEqual(result["combined_confidence"], 73.0)
        self.assertEqual(result["components"], {
            "indicator": 80.0, "historical": 70.0, "ml": 60.0
        })

    def test_missing_history_and_ml_uses_indicator_fallback(self):
        result = evaluate_final_decision(
            "SELL", 75, {"evidence_status": "INSUFFICIENT"},
            {"status": "UNAVAILABLE"},
        )
        self.assertEqual(result["decision"], "SELL")
        self.assertEqual(result["combined_confidence"], 75.0)
        self.assertIsNone(result["components"]["historical"])
        self.assertIsNone(result["components"]["ml"])

    def test_strong_historical_veto_blocks_high_indicator_score(self):
        result = evaluate_final_decision(
            "BUY", 99,
            {"evidence_status": "STRONG", "recent_weighted_win_rate": 20},
            {"status": "AVAILABLE", "probability": 99},
        )
        self.assertEqual(result["decision"], "NO_TRADE")
        self.assertTrue(result["historical_vetoed"])

    def test_confidence_threshold_blocks_trade(self):
        result = evaluate_final_decision(
            "SELL", 59, {}, {},
            DecisionConfig(minimum_combined_confidence=60),
        )
        self.assertEqual(result["decision"], "NO_TRADE")

    def test_boundary_at_veto_threshold_does_not_veto(self):
        result = evaluate_final_decision(
            "BUY", 80,
            {"evidence_status": "STRONG", "recent_weighted_win_rate": 35},
            {},
        )
        self.assertFalse(result["historical_vetoed"])

    def test_clamping_matches_source_semantics(self):
        result = evaluate_final_decision(
            "BUY", 120,
            {"evidence_status": "MODERATE", "recent_weighted_win_rate": -10},
            {"status": "AVAILABLE", "probability": 110},
        )
        self.assertEqual(result["components"], {
            "indicator": 100.0, "historical": 0.0, "ml": 100.0
        })


if __name__ == "__main__":
    unittest.main()
