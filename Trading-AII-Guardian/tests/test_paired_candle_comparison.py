import unittest
from datetime import datetime, timedelta, timezone

from guardian.shadow import run_paired_candle_strategy_comparison


def candles():
    start = datetime(2026, 12, 1, tzinfo=timezone.utc)
    closes = [1.1000, 1.1010, 1.1020, 1.1010, 1.1000]
    rows = []
    for i, close in enumerate(closes):
        rows.append({
            "timestamp": start + timedelta(minutes=i),
            "open": close, "high": close + .0002,
            "low": close - .0002, "close": close,
            "volume": 100 + i,
        })
    return rows


class PairedCandleComparisonTests(unittest.TestCase):
    def run_comparison(self, **overrides):
        args = dict(
            candles=candles(),
            baseline_evaluator=lambda history, context: "BUY",
            candidate_evaluator=lambda history, context: "BUY",
            proposal_id="guardian-proposal-abcdef123456",
            approval_status="approved_for_testing",
            source_commit="a" * 40,
            baseline_version="baseline-v1",
            candidate_version="candidate-v2",
            symbol="EUR/USD", timeframe="1m",
            warmup_candles=2, max_cases=10, min_cases=1,
        )
        args.update(overrides)
        return run_paired_candle_strategy_comparison(**args)

    def test_runs_same_prefix_and_scores_next_candle_outcomes(self):
        seen = []
        def baseline(history, context):
            seen.append(("baseline", len(history), context["decision_at"]))
            return "BUY"
        def candidate(history, context):
            seen.append(("candidate", len(history), context["decision_at"]))
            return "BUY"
        result = self.run_comparison(
            baseline_evaluator=baseline, candidate_evaluator=candidate
        )
        self.assertEqual(result["status"], "COMPLETED")
        self.assertEqual(result["case_count"], 3)
        self.assertEqual(len(seen), 6)
        for i in range(0, len(seen), 2):
            self.assertEqual(seen[i][1:], seen[i + 1][1:])
        self.assertEqual(
            result["comparison_type"],
            "PAIRED_POINT_IN_TIME_CANDLE_STRATEGY_COMPARISON",
        )
        self.assertTrue(result["replay"]["safety"]["current_and_future_ohlcv_hidden_from_evaluators"])

    def test_requires_approval_and_minimum_data(self):
        with self.assertRaises(PermissionError):
            self.run_comparison(approval_status="proposed")
        result = self.run_comparison(min_cases=10)
        self.assertEqual(result["status"], "INSUFFICIENT_DATA")

    def test_rejects_bad_neutral_threshold(self):
        with self.assertRaises(ValueError):
            self.run_comparison(neutral_threshold_bps=-1)


if __name__ == "__main__":
    unittest.main()
