import unittest
from datetime import datetime, timedelta, timezone

from guardian.strategy_replay import (
    FEATURE_NAMES, feature_distance, fit_logistic_regression,
    normalize_feature, normalize_feature_set, predict_logistic_model,
    replay_historical_evidence,
)


class StrategyReplayTests(unittest.TestCase):
    def test_feature_normalization_source_formulas_and_clamps(self):
        self.assertEqual(normalize_feature("rsi_norm", 75)["normalized_value"], 0.5)
        self.assertEqual(normalize_feature("adx_norm", 200)["normalized_value"], 2.0)
        self.assertEqual(normalize_feature("volume_ratio_norm", 3)["normalized_value"], 1.0)
        normalized = normalize_feature_set({"rsi_norm": 55})
        self.assertEqual(set(normalized["features"]), set(FEATURE_NAMES))
        self.assertEqual(normalized["features"]["rsi_norm"], 0.1)

    def test_weighted_feature_distance_tracks_missing_fields(self):
        left = {"rsi_norm": 0.5, "adx_norm": 1.0}
        right = {"rsi_norm": 0.0, "adx_norm": 0.5}
        result = feature_distance(left, right)
        self.assertAlmostEqual(result["distance"], 0.5)
        self.assertEqual(len(result["terms"]), 15)
        self.assertFalse(next(x for x in result["terms"] if x["feature"] == "bb_position")["used"])

    def test_historical_replay_filters_future_pending_wrong_market_and_outcome(self):
        now = datetime(2026, 12, 11, tzinfo=timezone.utc)
        features = {name: 0.0 for name in FEATURE_NAMES}
        base = {"symbol": "EUR/USD", "side": "BUY", "timeframe": "1m",
                "setup_features": features}
        rows = [
            dict(base, id=1, start_time=now-timedelta(days=1), result="WIN"),
            dict(base, id=2, start_time=now-timedelta(days=2), result="LOSS"),
            dict(base, id=3, start_time=now+timedelta(minutes=1), result="WIN"),
            dict(base, id=4, start_time=now-timedelta(days=2), result="WIN", status="PENDING"),
            dict(base, id=5, start_time=now-timedelta(days=2), result="DRAW"),
            dict(base, id=6, start_time=now-timedelta(days=2), result="WIN", symbol="GBP/USD"),
        ]
        result = replay_historical_evidence(
            features, rows, symbol="EUR/USD", side="BUY", timeframe="1m",
            decision_time=now, minimum_samples=1, strong_sample_minimum=2,
        )
        self.assertEqual(result["count"], 2)
        self.assertEqual(result["wins"], 1)
        self.assertEqual(result["losses"], 1)
        self.assertEqual(result["audit"]["lookahead_prevention"], True)
        reasons = {x["candidate_id"]: x["reason"] for x in result["excluded_candidates"]}
        self.assertEqual(reasons[3], "not_strictly_before_decision_time")
        self.assertEqual(reasons[4], "outcome_not_completed")
        self.assertEqual(reasons[5], "non_decisive_or_invalid_outcome")
        self.assertEqual(reasons[6], "market_key_mismatch")

    def test_historical_replay_uses_recency_similarity_and_effective_sample_size(self):
        now = datetime(2026, 12, 11, tzinfo=timezone.utc)
        features = {name: 0.0 for name in FEATURE_NAMES}
        rows = []
        for i in range(4):
            rows.append({"id": i, "symbol": "X", "side": "BUY", "timeframe": "1m",
                         "start_time": now-timedelta(days=i+1),
                         "result": "WIN" if i < 3 else "LOSS",
                         "setup_features": features})
        result = replay_historical_evidence(
            features, rows, symbol="X", side="BUY", timeframe="1m",
            decision_time=now, half_life_days=2, minimum_samples=2,
            strong_sample_minimum=10,
        )
        self.assertEqual(result["count"], 4)
        self.assertGreater(result["recent_weighted_win_rate"], 50)
        self.assertGreater(result["effective_sample_size"], 0)
        self.assertEqual(len(result["selected_trades"]), 4)

    def test_historical_requires_timezone_aware_decision_time(self):
        with self.assertRaises(ValueError):
            replay_historical_evidence({}, [], symbol="X", side="BUY",
                                       timeframe="1m", decision_time=datetime(2026, 1, 1))

    def test_ml_fit_requires_sample_count_and_both_classes(self):
        rows = [{"result": "WIN", "setup_features": {"f": 1}} for _ in range(3)]
        small = fit_logistic_regression(rows, feature_names=["f"], minimum_samples=4)
        self.assertEqual(small["status"], "INSUFFICIENT_TRAINING_DATA")
        one_class = fit_logistic_regression(rows, feature_names=["f"], minimum_samples=2,
                                            iterations=3)
        self.assertEqual(one_class["status"], "INSUFFICIENT_CLASS_DIVERSITY")

    def test_ml_fit_and_prediction_are_deterministic_and_expose_steps(self):
        rows = []
        for i in range(20):
            rows.append({"id": i, "result": "WIN" if i % 2 else "LOSS",
                         "setup_features": {"f": float(i) / 10}})
        model = fit_logistic_regression(
            rows, feature_names=["f"], minimum_samples=10, iterations=8,
            learning_rate=0.1, l2=0.01,
        )
        self.assertEqual(model["status"], "TRAINED")
        self.assertEqual(len(model["iterations"]), 8)
        self.assertEqual(model["training_samples"], 20)
        prediction = predict_logistic_model(model, {"f": 1.2}, minimum_samples=10)
        self.assertEqual(prediction["status"], "AVAILABLE")
        self.assertGreater(prediction["probability"], 0)
        self.assertLess(prediction["probability"], 100)
        self.assertEqual(prediction["evidence"]["calibration"], "NOT_ESTABLISHED")

    def test_ml_prediction_refuses_undertrained_and_bad_model(self):
        self.assertEqual(predict_logistic_model(None, {})["status"], "UNAVAILABLE")
        self.assertEqual(predict_logistic_model(
            {"training_samples": 2}, {}, minimum_samples=3
        )["status"], "INSUFFICIENT_TRAINING_DATA")
        self.assertEqual(predict_logistic_model(
            {"training_samples": 10, "weights": [1, 2], "feature_names": ["f"],
             "bias": 0}, {"f": 1}, minimum_samples=3
        )["status"], "UNAVAILABLE")


    def test_source_setup_feature_builder_matches_expected_formula_steps(self):
        from guardian.strategy_replay import build_setup_features_from_snapshot
        close = [100 + i * 0.5 for i in range(60)]
        volume = [100 + i for i in range(60)]
        indicator = {
            "rsi": 60, "adx_val": 25, "vwap": 112,
            "upper": 135, "lower": 120,
            "directional_votes": {"BUY": 3, "SELL": 1},
            "confidence": 72, "candle_strength": 0.8, "trend_strength": 0.7,
            "atr": 1.5,
        }
        result = build_setup_features_from_snapshot(close, indicator, volume=volume)
        self.assertEqual(result["feature_count"], 15)
        self.assertAlmostEqual(result["raw_features"]["rsi_norm"], 60)
        self.assertAlmostEqual(result["raw_features"]["volume_ratio_norm"], 159 / 149.5)
        self.assertAlmostEqual(result["features"]["directional_confidence_norm"], 0.72)
        self.assertAlmostEqual(result["intermediates"]["atr_percent"], 1.5 / close[-1] * 100)
        self.assertIn("source rolling true-range", result["parity_note"])

    def test_source_setup_feature_builder_rejects_invalid_candle_series(self):
        from guardian.strategy_replay import build_setup_features_from_snapshot
        with self.assertRaises(ValueError):
            build_setup_features_from_snapshot([], {})
        with self.assertRaises(ValueError):
            build_setup_features_from_snapshot([1, 2], {}, volume=[1])


    def test_setup_feature_builder_recomputes_source_atr_from_ohlc(self):
        from guardian.strategy_replay import build_setup_features_from_snapshot
        close = [10 + i for i in range(20)]
        high = [value + 2 for value in close]
        low = [value - 1 for value in close]
        result = build_setup_features_from_snapshot(
            close, {"directional_votes": {"BUY": 1, "SELL": 1}},
            high=high, low=low, atr_period=3,
        )
        self.assertEqual(result["intermediates"]["true_range"][0], 3)
        self.assertAlmostEqual(result["intermediates"]["atr_value"], 3)
        self.assertEqual(len(result["intermediates"]["atr_series"]), 20)


    def test_ml_training_enforces_market_and_strict_point_in_time_cutoff(self):
        from guardian.strategy_replay import train_ml_point_in_time
        now = datetime(2026, 12, 11, tzinfo=timezone.utc)
        rows = []
        for i in range(12):
            rows.append({
                "id": i, "symbol": "X", "side": "BUY", "timeframe": "1m",
                "start_time": now - timedelta(days=i + 1),
                "result": "WIN" if i % 2 else "LOSS",
                "setup_features": {"f": float(i)},
            })
        rows.extend([
            dict(rows[0], id=20, start_time=now, result="WIN"),
            dict(rows[0], id=21, symbol="Y"),
            dict(rows[0], id=22, status="PENDING"),
            dict(rows[0], id=23, result="DRAW"),
        ])
        result = train_ml_point_in_time(
            rows, symbol="X", side="BUY", timeframe="1m", decision_time=now,
            feature_names=["f"], minimum_samples=10, iterations=5,
        )
        self.assertEqual(result["status"], "TRAINED")
        self.assertEqual(result["training_samples"], 12)
        self.assertTrue(result["point_in_time_audit"]["strict_before_cutoff_enforced"])
        reasons = {x["id"]: x["reason"] for x in result["point_in_time_audit"]["excluded_rows"]}
        self.assertEqual(reasons[20], "not_strictly_before_training_time")
        self.assertEqual(reasons[21], "market_key_mismatch")
        self.assertEqual(reasons[22], "outcome_not_completed")
        self.assertEqual(reasons[23], "non_decisive_or_invalid_outcome")


if __name__ == "__main__":
    unittest.main()
