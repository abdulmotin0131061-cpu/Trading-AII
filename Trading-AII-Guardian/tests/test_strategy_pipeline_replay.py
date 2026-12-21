import unittest
from datetime import datetime, timedelta, timezone

from guardian.strategy_pipeline_replay import replay_guardian_strategy


def fixture_case():
    now = datetime(2026, 12, 11, 12, tzinfo=timezone.utc)
    close = [1.1 + i * .0002 + (i % 4) * .00001 for i in range(60)]
    high = [x + .0003 for x in close]
    low = [x - .0002 for x in close]
    volume = [100 + (i % 7) * 4 for i in range(60)]
    indicator = {
        "rsi": 62, "adx_val": 28, "vwap": close[-1] - .0001,
        "upper": close[-1] + .002, "lower": close[-1] - .002,
        "directional_votes": {"BUY": 5, "SELL": 1},
        "confidence": 78, "candle_strength": .7, "trend_strength": .8,
    }
    rows = []
    for i in range(60):
        rows.append({
            "id": i + 1, "symbol": "EUR/USD", "side": "BUY",
            "timeframe": "1m", "status": "COMPLETED",
            "result": "WIN" if i % 3 else "LOSS",
            "start_time": now - timedelta(minutes=120 - i),
            "setup_features": {
                "rsi_norm": .2 + i * .001, "adx_norm": .5,
                "bb_position": .6, "ema_spread_norm": .1,
                "macd_hist_norm": .02, "vwap_distance_norm": .01,
                "volume_ratio_norm": .4, "atr_pct_norm": .2,
                "sma20_sma50_norm": .1, "price_sma20_norm": .02,
                "candle_strength": .7, "trend_strength": .8,
                "directional_confidence_norm": .78,
                "buy_vote_ratio": .8, "sell_vote_ratio": .2,
            },
        })
    return {
        "decision_time": now, "symbol": "EUR/USD", "side": "BUY",
        "timeframe": "1m", "close": close, "high": high, "low": low,
        "volume": volume, "indicator_snapshot": indicator,
        "historical_candidates": rows, "training_rows": rows,
    }


class StrategyPipelineReplayTests(unittest.TestCase):
    def kwargs(self):
        return dict(
            proposal_id="guardian-proposal-abcdef123456",
            approval_status="approved_for_testing",
            baseline_version="source-main-pinned-fixture",
            guardian_version="guardian-pipeline-v1",
            historical_minimum_samples=5,
            historical_strong_sample_minimum=20,
            ml_minimum_samples=10,
            minimum_ml_prediction_samples=10,
            ml_iterations=8,
        )

    def test_composes_features_history_ml_and_final_decision(self):
        result = replay_guardian_strategy([fixture_case()], **self.kwargs())
        self.assertEqual(result["status"], "COMPLETED")
        self.assertEqual(result["case_count"], 1)
        case = result["decisions"][0]
        self.assertEqual(len(case["feature_stage"]["features"]), 15)
        self.assertTrue(case["audit"]["historical_strict_before_cutoff"])
        self.assertTrue(case["audit"]["ml_strict_before_cutoff"])
        self.assertEqual(case["ml_training_stage"]["status"], "TRAINED")
        self.assertIn(case["final_decision_stage"]["decision"], {"BUY", "NO_TRADE"})
        self.assertFalse(result["safety"]["broker_order_sent"])

    def test_requires_explicit_approval(self):
        args = self.kwargs()
        args["approval_status"] = "proposed"
        with self.assertRaises(PermissionError):
            replay_guardian_strategy([fixture_case()], **args)

    def test_fingerprint_is_deterministic(self):
        first = replay_guardian_strategy([fixture_case()], **self.kwargs())
        second = replay_guardian_strategy([fixture_case()], **self.kwargs())
        self.assertEqual(first["result_fingerprint"], second["result_fingerprint"])

    def test_rejects_missing_snapshot_fields_and_bad_side(self):
        case = fixture_case()
        del case["training_rows"]
        with self.assertRaisesRegex(ValueError, "missing required"):
            replay_guardian_strategy([case], **self.kwargs())
        case = fixture_case()
        case["side"] = "HOLD"
        with self.assertRaisesRegex(ValueError, "side"):
            replay_guardian_strategy([case], **self.kwargs())

    def test_rejects_naive_decision_time_and_oversized_batch(self):
        case = fixture_case()
        case["decision_time"] = datetime(2026, 12, 11, 12)
        with self.assertRaisesRegex(ValueError, "timezone"):
            replay_guardian_strategy([case], **self.kwargs())
        with self.assertRaisesRegex(ValueError, "max_cases"):
            replay_guardian_strategy([fixture_case(), fixture_case()],
                                     max_cases=1, **self.kwargs())


if __name__ == "__main__":
    unittest.main()
