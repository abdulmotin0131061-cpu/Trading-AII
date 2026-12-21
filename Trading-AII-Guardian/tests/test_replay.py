import unittest
from datetime import datetime, timedelta, timezone

from guardian.replay import normalize_candles, replay_paired_decisions


def sample_candles(count=8):
    start = datetime(2026, 1, 1, tzinfo=timezone.utc)
    return [
        {"timestamp": (start + timedelta(minutes=i)).isoformat(),
         "open": 100 + i, "high": 102 + i, "low": 99 + i,
         "close": 101 + i, "volume": 10 + i}
        for i in range(count)
    ]


class CandleReplayTests(unittest.TestCase):
    def test_requires_approval(self):
        with self.assertRaises(PermissionError):
            replay_paired_decisions(
                sample_candles(), baseline_evaluator=lambda h, c: "BUY",
                candidate_evaluator=lambda h, c: "SELL",
                baseline_version="base", candidate_version="candidate",
                proposal_id="p1", approval_status="proposed",
                symbol="EUR/USD", timeframe="1m", warmup_candles=2,
            )

    def test_both_evaluators_receive_identical_past_only_data(self):
        seen = []
        def baseline(history, context):
            seen.append(("base", len(history), context["decision_at"]))
            self.assertEqual(len(history), context["history_count"])
            self.assertNotIn("close", context)
            return "BUY"
        def candidate(history, context):
            seen.append(("candidate", len(history), context["decision_at"]))
            return "SELL"
        result = replay_paired_decisions(
            sample_candles(), baseline_evaluator=baseline,
            candidate_evaluator=candidate, baseline_version="abc",
            candidate_version="def", proposal_id="p1",
            approval_status="approved_for_testing", symbol="EUR/USD",
            timeframe="1m", warmup_candles=2,
        )
        self.assertEqual(result["paired_case_count"], 6)
        self.assertEqual(seen[0][1:], seen[1][1:])
        self.assertTrue(result["safety"]["current_and_future_ohlcv_hidden_from_evaluators"])
        self.assertFalse(result["safety"]["proposal_source_executed"])

    def test_rejects_unsorted_duplicate_or_invalid_ohlcv(self):
        rows = sample_candles()
        with self.assertRaisesRegex(ValueError, "increasing"):
            normalize_candles([rows[1], rows[0]])
        bad = sample_candles()
        bad[2]["low"] = 1000
        with self.assertRaisesRegex(ValueError, "low is inconsistent"):
            normalize_candles(bad)

    def test_rejects_naive_timestamps_and_nonfinite_values(self):
        rows = sample_candles()
        rows[0]["timestamp"] = "2026-01-01T00:00:00"
        with self.assertRaisesRegex(ValueError, "timezone"):
            normalize_candles(rows)
        rows = sample_candles()
        rows[0]["close"] = float("nan")
        with self.assertRaisesRegex(ValueError, "finite"):
            normalize_candles(rows)

    def test_rejects_insufficient_and_oversized_replay(self):
        args = dict(
            baseline_evaluator=lambda h, c: "BUY",
            candidate_evaluator=lambda h, c: "SELL",
            baseline_version="abc", candidate_version="def",
            proposal_id="p1", approval_status="approved_for_testing",
            symbol="EUR/USD", timeframe="1m", warmup_candles=3,
        )
        with self.assertRaisesRegex(ValueError, "insufficient"):
            replay_paired_decisions(sample_candles(3), **args)
        with self.assertRaisesRegex(ValueError, "max_cases"):
            replay_paired_decisions(sample_candles(10), max_cases=2, **args)


if __name__ == "__main__":
    unittest.main()
