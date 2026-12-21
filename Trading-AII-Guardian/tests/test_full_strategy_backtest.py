import unittest
from datetime import datetime, timedelta, timezone

from guardian.full_strategy_backtest import run_full_strategy_backtest


def make_case(index=0, direction="UP", **extra):
    now = datetime(2026, 12, 11, 12, tzinfo=timezone.utc) + timedelta(minutes=index)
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
    exit_price = close[-1] * (1.001 if direction == "UP" else
                              .999 if direction == "DOWN" else 1.0)
    case = {
        "case_id": f"case-{index}", "decision_time": now,
        "outcome_time": now + timedelta(minutes=1),
        "entry_price": close[-1], "exit_price": exit_price,
        "symbol": "EUR/USD", "side": "BUY", "timeframe": "1m",
        "close": close, "high": high, "low": low, "volume": volume,
        "indicator_snapshot": indicator,
        "historical_candidates": rows, "training_rows": rows,
    }
    case.update(extra)
    return case


class FullStrategyBacktestTests(unittest.TestCase):
    def kwargs(self):
        return dict(
            proposal_id="guardian-proposal-abcdef123456",
            approval_status="approved_for_testing",
            baseline_version="source-fixture-v1",
            guardian_version="guardian-v1",
            historical_minimum_samples=5,
            historical_strong_sample_minimum=20,
            ml_minimum_samples=10,
            minimum_ml_prediction_samples=10,
            ml_iterations=8,
        )

    def test_scores_forward_market_outcome_and_reports_coverage(self):
        result = run_full_strategy_backtest([make_case()], **self.kwargs())
        self.assertEqual(result["status"], "COMPLETED")
        self.assertEqual(result["case_count"], 1)
        self.assertEqual(result["metrics"]["signals"] + result["metrics"]["no_trade"], 1)
        self.assertIn(result["cases"][0]["outcome"], {"WIN", "LOSS", "DRAW", "NO_TRADE"})
        self.assertFalse(result["safety"]["broker_order_sent"])
        self.assertIsNone(result["economics"])

    def test_requires_approval_and_future_outcome(self):
        args = self.kwargs()
        args["approval_status"] = "proposed"
        with self.assertRaises(PermissionError):
            run_full_strategy_backtest([make_case()], **args)
        bad = make_case()
        bad["outcome_time"] = bad["decision_time"]
        with self.assertRaisesRegex(ValueError, "strictly after"):
            run_full_strategy_backtest([bad], **self.kwargs())

    def test_rejects_nonchronological_duplicate_or_invalid_price(self):
        a, b = make_case(0), make_case(1)
        with self.assertRaisesRegex(ValueError, "chronological"):
            run_full_strategy_backtest([b, a], **self.kwargs())
        b["case_id"] = a["case_id"]
        with self.assertRaisesRegex(ValueError, "unique"):
            run_full_strategy_backtest([a, b], **self.kwargs())
        a = make_case()
        a["entry_price"] = 0
        with self.assertRaisesRegex(ValueError, "positive"):
            run_full_strategy_backtest([a], **self.kwargs())

    def test_economics_only_when_explicit_terms_cover_every_signal(self):
        result = run_full_strategy_backtest(
            [make_case(stake=10, payout_rate=.8)], **self.kwargs()
        )
        if result["metrics"]["signals"]:
            self.assertEqual(result["economics_status"], "ESTIMATED_FROM_EXPLICIT_TERMS")
            self.assertIsNotNone(result["economics"])
        else:
            self.assertIsNone(result["economics"])


if __name__ == "__main__":
    unittest.main()
