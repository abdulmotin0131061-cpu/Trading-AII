import unittest

from guardian.performance import analyze_verified_outcomes


def event(result, symbol="EUR/USD", side="BUY", when="2026-01-01T00:00:00+00:00", pnl=None):
    return {
        "component": "outcome.verification",
        "occurred_at": when,
        "symbol": symbol,
        "inputs": {"side": side},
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
        self.assertEqual(report["longest_win_streak"], 1)  # DRAW breaks a streak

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
