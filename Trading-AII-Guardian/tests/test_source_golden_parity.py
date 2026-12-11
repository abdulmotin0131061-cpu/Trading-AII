"""Pinned golden-parity checks against Trading-AII main.py.

Reference commit: 39d610b47604f93574171cc9d8224f8980417602
Reference formulas are copied into this test module only; main.py is never imported
because importing it initializes credentials, database pools and runtime services.
These tests prove formula parity for the covered deterministic fixtures, not complete
runtime/SQL/API/indicator-pipeline equivalence.
"""
import math
import unittest
from datetime import datetime, timedelta, timezone

from guardian.strategy_replay import (
    FEATURE_NAMES, SIMILARITY_WEIGHTS, fit_logistic_regression, predict_logistic_model,
    replay_historical_evidence,
)
from guardian.decision_engine import DecisionConfig, evaluate_final_decision


SOURCE_COMMIT = "39d610b47604f93574171cc9d8224f8980417602"


def source_sigmoid(z):
    clipped = max(-30.0, min(30.0, float(z)))
    return 1.0 / (1.0 + math.exp(-clipped))


def source_fit(rows, feature_names, l2, lr, iterations):
    x = [[float(row["setup_features"].get(name, 0.0))
          for name in feature_names] for row in rows]
    y = [1.0 if row["result"] == "WIN" else 0.0 for row in rows]
    n, p = len(x), len(feature_names)
    mean = [sum(row[j] for row in x) / n for j in range(p)]
    std = [math.sqrt(sum((row[j] - mean[j]) ** 2 for row in x) / n)
           for j in range(p)]
    std = [1.0 if value < 1e-9 else value for value in std]
    x_std = [[(row[j] - mean[j]) / std[j] for j in range(p)] for row in x]
    weights, bias = [0.0] * p, 0.0
    for _ in range(iterations):
        pred = [source_sigmoid(sum(a * b for a, b in zip(row, weights)) + bias)
                for row in x_std]
        error = [a - b for a, b in zip(pred, y)]
        grad_w = [sum(x_std[i][j] * error[i] for i in range(n)) / n
                  + l2 * weights[j] for j in range(p)]
        grad_b = sum(error) / n
        weights = [w - lr * g for w, g in zip(weights, grad_w)]
        bias -= lr * grad_b
    pred = [source_sigmoid(sum(a * b for a, b in zip(row, weights)) + bias)
            for row in x_std]
    accuracy = sum((p >= .5) == (label == 1.0)
                   for p, label in zip(pred, y)) / n
    raw_weights = [weights[j] / std[j] for j in range(p)]
    raw_bias = bias - sum(mean[j] * raw_weights[j] for j in range(p))
    return raw_weights, raw_bias, accuracy


def source_distance(left, right, weights):
    total = weight_sum = 0.0
    for name, weight in weights.items():
        a, b = float(left.get(name, float("nan"))), float(right.get(name, float("nan")))
        if math.isfinite(a) and math.isfinite(b):
            total += weight * abs(a - b)
            weight_sum += weight
    return total / weight_sum if weight_sum else math.inf


class SourceGoldenParityTests(unittest.TestCase):
    def test_source_commit_is_pinned(self):
        self.assertEqual(len(SOURCE_COMMIT), 40)

    def test_historical_similarity_and_recency_match_source_formula(self):
        now = datetime(2026, 12, 11, tzinfo=timezone.utc)
        features = {name: 0.0 for name in FEATURE_NAMES}
        candidates = []
        for i, (result, days, offset) in enumerate([
            ("WIN", 1, 0.02), ("LOSS", 10, 0.04), ("WIN", 30, 0.08),
        ]):
            other = dict(features)
            other["rsi_norm"] = offset
            candidates.append({
                "id": i + 1, "symbol": "EUR/USD", "side": "BUY",
                "timeframe": "1min", "status": "COMPLETED", "result": result,
                "start_time": now - timedelta(days=days), "setup_features": other,
            })
        replay = replay_historical_evidence(
            features, candidates, symbol="EUR/USD", side="BUY", timeframe="1min",
            decision_time=now, distance_threshold=.42, top_n=500,
            half_life_days=30, minimum_samples=1, strong_sample_minimum=100,
        )
        # The source formula uses the same weighted absolute distance,
        # 0.5 ** (age / 30), and clamped similarity multiplier.
        weights = []
        wins = []
        for row in candidates:
            distance = source_distance(features, row["setup_features"],
                                       SIMILARITY_WEIGHTS)
            recency = .5 ** ((now - row["start_time"]).total_seconds() / 86400 / 30)
            similarity = max(.05, min(1.0, 1.0 - distance / max(.42, 1e-9)))
            weights.append(recency * similarity)
            wins.append(1.0 if row["result"] == "WIN" else 0.0)
        total = sum(weights)
        expected_rate = sum(w * y for w, y in zip(weights, wins)) / total * 100
        expected_ess = total ** 2 / sum(w * w for w in weights)
        self.assertAlmostEqual(replay["recent_weighted_win_rate"], expected_rate, places=10)
        self.assertAlmostEqual(replay["effective_sample_size"], expected_ess, places=10)
        self.assertEqual(replay["count"], 3)

    def test_logistic_training_matches_numpy_source_reference(self):
        rows = [
            {"result": "WIN" if i % 3 else "LOSS",
             "setup_features": {"f1": i / 7, "f2": (i % 4) - 1.5}}
            for i in range(30)
        ]
        expected_w, expected_b, expected_acc = source_fit(
            rows, ["f1", "f2"], l2=.01, lr=.1, iterations=17
        )
        actual = fit_logistic_regression(
            rows, feature_names=["f1", "f2"], minimum_samples=10,
            l2=.01, learning_rate=.1, iterations=17,
        )
        for actual_weight, expected_weight in zip(actual["weights"], expected_w):
            self.assertAlmostEqual(actual_weight, expected_weight, places=9)
        self.assertAlmostEqual(actual["bias"], expected_b, places=9)
        self.assertAlmostEqual(actual["train_accuracy"], expected_acc, places=12)
        self.assertEqual(actual["data_quality"]["probability_calibration"],
                         "NOT_ESTABLISHED")

    def test_logistic_prediction_matches_source_dot_sigmoid(self):
        model = {"status": "TRAINED", "training_samples": 100,
                 "feature_names": ["a", "b"], "weights": [0.25, -0.4],
                 "bias": 0.13, "train_accuracy": .6}
        features = {"a": .8, "b": -.2}
        expected = source_sigmoid(.8 * .25 + (-.2) * (-.4) + .13) * 100
        actual = predict_logistic_model(model, features, minimum_samples=50)
        self.assertEqual(actual["status"], "AVAILABLE")
        self.assertAlmostEqual(actual["probability"], expected, places=12)

    def test_final_decision_matches_source_weighting_and_veto(self):
        config = DecisionConfig(.5, .3, .2, 60, 35)
        cases = [
            ("BUY", 72, {"evidence_status": "MODERATE",
                         "recent_weighted_win_rate": 65},
             {"status": "AVAILABLE", "probability": 55}, "BUY"),
            ("SELL", 80, {"evidence_status": "STRONG",
                          "recent_weighted_win_rate": 30},
             {"status": "AVAILABLE", "probability": 95}, "NO_TRADE"),
            ("BUY", 59, {"evidence_status": "WEAK",
                         "recent_weighted_win_rate": 90},
             {"status": "UNAVAILABLE", "probability": None}, "NO_TRADE"),
        ]
        for side, indicator, history, ml, expected_decision in cases:
            actual = evaluate_final_decision(
                side, indicator, history, ml, config
            )
            indicator_value = max(0.0, min(100.0, indicator))
            parts = [(indicator_value, .5)]
            if history["evidence_status"] in {"MODERATE", "STRONG"}:
                parts.append((max(0.0, min(100.0,
                    history["recent_weighted_win_rate"])), .3))
            if ml["status"] == "AVAILABLE" and ml["probability"] is not None:
                parts.append((max(0.0, min(100.0, ml["probability"])), .2))
            combined = sum(v * w for v, w in parts) / sum(w for _, w in parts)
            veto = (history["evidence_status"] == "STRONG"
                    and history["recent_weighted_win_rate"] < 35)
            source_decision = side if not veto and combined >= 60 else "NO_TRADE"
            self.assertEqual(actual["decision"], source_decision)
            self.assertEqual(actual["decision"], expected_decision)
            self.assertAlmostEqual(actual["combined_confidence"], round(combined, 2))


if __name__ == "__main__":
    unittest.main()
