import unittest

from guardian.performance import analyze_verified_outcomes


def event(result, symbol="EUR/USD", side="BUY", when="2026-01-01T00:00:00+00:00", pnl=None):
    return {
        "component": "outcome.verification",
        "occurred_at": when,
        "symbol": symbol,
        "inputs": {"side": side, "timeframe": "1min", "market_condition": "ATR_VOLATILITY_NORMAL", "market_regime": "TRENDING_BULLISH",
                   "volatility_state": "NORMAL",
                   "indicator_confidence": 72.5, "ml_status": "AVAILABLE"},
        "outputs": {"result": result, **({"net_pnl": pnl} if pnl is not None else {})},
    }


class PerformanceTests(unittest.TestCase):
    def test_counts_rates_and_streaks_from_verified_events(self):
        report = analyze_verified_outcomes([
            event("WIN", when="2026-01-01T00:00:00Z"),
            event("LOSS", when="2026-01-01T00:01:00Z"),
            event("LOSS", when="2026-01-01T00:02:00Z"),
            event("DRAW", when="2026-01-01T00:03:00Z"),
        ])
        self.assertEqual(report["verified_outcomes"], 4)
        self.assertEqual(report["wins"], 1)
        self.assertEqual(report["losses"], 2)
        self.assertEqual(report["draws"], 1)
        self.assertEqual(report["win_rate_percent"], 33.33)
        self.assertEqual(report["longest_loss_streak"], 2)
        self.assertEqual(report["by_asset"]["EUR/USD"]["verified_outcomes"], 4)
        self.assertEqual(report["by_timeframe"]["1min"]["verified_outcomes"], 4)
        self.assertEqual(report["by_market_condition"]["ATR_VOLATILITY_NORMAL"]["verified_outcomes"], 4)
        self.assertEqual(report["by_volatility_state"]["NORMAL"]["verified_outcomes"], 4)
        self.assertEqual(report["by_market_regime"]["TRENDING_BULLISH"]["verified_outcomes"], 4)
        self.assertEqual(report["by_signal_score_band"]["HIGH_SCORE_60_PLUS"]["verified_outcomes"], 4)
        self.assertIn("not a calibrated win probability", report["signal_score_note"])
        self.assertEqual(report["longest_win_streak"], 1)  # DRAW breaks a streak

    def test_best_worst_asset_requires_minimum_segment_sample(self):
        events = []
        for i in range(6):
            events.append({
                "component": "outcome.verification", "symbol": "EUR/USD",
                "inputs": {"side": "BUY", "market_condition": "TRENDING"},
                "outputs": {"result": "WIN" if i < 5 else "LOSS"},
                "occurred_at": f"2026-01-01T00:0{i}:00Z",
            })
        for i in range(6):
            events.append({
                "component": "outcome.verification", "symbol": "GBP/USD",
                "inputs": {"side": "SELL", "market_condition": "RANGING"},
                "outputs": {"result": "LOSS" if i < 5 else "WIN"},
                "occurred_at": f"2026-01-01T00:1{i}:00Z",
            })
        report = analyze_verified_outcomes(events)
        self.assertEqual(report["asset_leaders"]["best"], "EUR/USD")
        self.assertEqual(report["asset_leaders"]["worst"], "GBP/USD")
        self.assertEqual(report["market_condition_leaders"]["best"], "TRENDING")
        self.assertEqual(report["market_condition_leaders"]["worst"], "RANGING")

    def test_wilson_interval_reports_uncertainty_for_small_samples(self):
        small = analyze_verified_outcomes([event("WIN"), event("WIN"), event("LOSS")])
        interval = small["win_rate_wilson_95_ci_percent"]
        self.assertEqual(small["win_rate_percent"], 66.67)
        self.assertIsNotNone(interval)
        self.assertLess(interval[0], small["win_rate_percent"])
        self.assertGreater(interval[1], small["win_rate_percent"])
        self.assertEqual(small["confidence_interval_method"].split(";")[0],
                         "Wilson score interval, two-sided 95%")

    def test_wilson_interval_handles_perfect_and_zero_win_samples(self):
        perfect = analyze_verified_outcomes([event("WIN") for _ in range(5)])
        zero = analyze_verified_outcomes([event("LOSS") for _ in range(5)])
        self.assertLess(perfect["win_rate_wilson_95_ci_percent"][0], 100)
        self.assertEqual(perfect["win_rate_wilson_95_ci_percent"][1], 100)
        self.assertEqual(zero["win_rate_wilson_95_ci_percent"][0], 0)
        self.assertGreater(zero["win_rate_wilson_95_ci_percent"][1], 0)

    def test_streak_order_normalizes_mixed_timezone_offsets(self):
        report = analyze_verified_outcomes([
            event("WIN", when="2026-01-01T01:00:00+02:00"),
            event("LOSS", when="2025-12-31T23:30:00+00:00"),
            event("LOSS", when="2026-01-01T01:00:00+01:00"),
        ])
        # UTC order: WIN at 23:00, LOSS at 23:30, LOSS at 00:00 next day.
        self.assertEqual(report["longest_loss_streak"], 2)
        self.assertEqual(report["longest_win_streak"], 1)

    def test_does_not_invent_profit_factor_or_drawdown_without_pnl(self):
        report = analyze_verified_outcomes([event("WIN"), event("LOSS")])
        self.assertIsNone(report["profit_factor"])
        self.assertIsNone(report["max_drawdown_in_recorded_pnl_units"])
        self.assertIsNone(report["expectancy"])
        self.assertIn("UNAVAILABLE", report["monetary_metrics_status"])

    def test_calculates_recorded_pnl_metrics_when_available(self):
        report = analyze_verified_outcomes([
            event("WIN", when="2026-01-01T00:00:00Z", pnl=8),
            event("LOSS", when="2026-01-01T00:01:00Z", pnl=-5),
            event("LOSS", when="2026-01-01T00:02:00Z", pnl=-2),
        ])
        self.assertEqual(report["net_pnl"], 1)
        self.assertAlmostEqual(report["expectancy"], 1 / 3, places=6)
        self.assertAlmostEqual(report["profit_factor"], 8 / 7, places=6)
        self.assertEqual(report["max_drawdown_in_recorded_pnl_units"], 7)


if __name__ == "__main__":
    unittest.main()
