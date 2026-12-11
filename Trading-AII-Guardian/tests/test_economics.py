import unittest

from guardian.economics import (\n    calculate_trade_net_pnl,\n    summarize_paper_observations,\n    summarize_trade_economics,\n)


class TradeEconomicsTests(unittest.TestCase):
    def test_win_loss_draw_with_explicit_costs(self):
        win = calculate_trade_net_pnl("WIN", 100, 0.8, fee=1, slippage_bps=10)
        loss = calculate_trade_net_pnl("LOSS", 100, 0.8, fee=1, slippage_bps=10)
        draw = calculate_trade_net_pnl("DRAW", 100, 0.8, fee=1, slippage_bps=10)
        self.assertAlmostEqual(win["net_pnl"], 78.9)
        self.assertAlmostEqual(loss["net_pnl"], -101.1)
        self.assertAlmostEqual(draw["net_pnl"], -1.1)

    def test_summary_expectancy_profit_factor_and_drawdown(self):
        report = summarize_trade_economics([
            {"result": "WIN", "stake": 100, "payout_rate": 0.8},
            {"result": "LOSS", "stake": 100, "payout_rate": 0.8},
            {"result": "WIN", "stake": 50, "payout_rate": 0.8},
        ], starting_equity=1000)
        self.assertAlmostEqual(report["net_pnl"], 20)
        self.assertAlmostEqual(report["expectancy_per_trade"], 20 / 3)
        self.assertAlmostEqual(report["profit_factor"], 1.2)
        self.assertAlmostEqual(report["max_drawdown"], 100)
        self.assertAlmostEqual(report["ending_equity"], 1020)
        self.assertEqual(report["trade_count"], 3)

    def test_draws_are_excluded_from_decisive_win_rate(self):
        report = summarize_trade_economics([
            {"result": "WIN", "stake": 10, "payout_rate": 0.75},
            {"result": "DRAW", "stake": 10, "payout_rate": 0.75},
        ], starting_equity=100)
        self.assertEqual(report["win_rate_percent"], 100)
        self.assertEqual(report["decisive_trades"], 1)
        self.assertEqual(report["draws"], 1)

    def test_rejects_missing_or_invalid_assumptions(self):
        bad = [
            ({"result": "WIN", "stake": 0, "payout_rate": 0.8}, 100),
            ({"result": "WIN", "stake": 10, "payout_rate": -0.1}, 100),
            ({"result": "MAYBE", "stake": 10, "payout_rate": 0.8}, 100),
            ({"result": "LOSS", "stake": 10}, 100),
            ({"result": "WIN", "stake": 10, "payout_rate": 0.8, "slippage_bps": 10001}, 100),
            ({"result": "WIN", "stake": 1e308, "payout_rate": 1e308}, 100),
        ]
        for trade, equity in bad:
            with self.subTest(trade=trade):
                with self.assertRaises(ValueError):
                    summarize_trade_economics([trade], starting_equity=equity)

    def test_paper_join_uses_explicit_terms_and_timestamp_order(self):
        observations = [
            {"trace_id": "later", "result": "LOSS", "result_integrity": "MATCH", "occurred_at": "2026-01-02T00:00:00Z"},
            {"trace_id": "early", "result": "WIN", "result_integrity": "MATCH", "occurred_at": "2026-01-01T00:00:00+00:00"},
            {"trace_id": "bad", "result": "WIN", "result_integrity": "RESULT_PRICE_MISMATCH", "occurred_at": "2026-01-03T00:00:00Z"},
            {"trace_id": "missing", "result": "WIN", "result_integrity": "MATCH", "occurred_at": "2026-01-04T00:00:00Z"},
        ]
        terms = {
            "early": {"stake": 100, "payout_rate": 0.8},
            "later": {"stake": 100, "payout_rate": 0.8},
            "bad": {"stake": 100, "payout_rate": 0.8},
        }
        report = summarize_paper_observations(observations, terms, starting_equity=1000)
        self.assertEqual(report["eligible_trade_count"], 2)
        self.assertEqual(report["missing_terms_count"], 1)
        self.assertEqual(report["integrity_excluded_count"], 1)
        self.assertEqual(report["economics"]["equity_curve"], [1080.0, 980.0])

    def test_paper_join_reports_no_estimate_without_explicit_terms(self):
        report = summarize_paper_observations(
            [{"trace_id": "x", "result": "WIN", "result_integrity": "MATCH",
              "occurred_at": "2026-01-01T00:00:00Z"}],
            {}, starting_equity=1000,
        )
        self.assertIsNone(report["economics"])
        self.assertEqual(report["status"], "INSUFFICIENT_EXPLICIT_ECONOMIC_DATA")

    def test_paper_join_rejects_naive_timestamp_and_duplicate_trace(self):
        with self.assertRaises(ValueError):
            summarize_paper_observations(
                [{"trace_id": "x", "result": "WIN", "result_integrity": "MATCH",
                  "occurred_at": "2026-01-01T00:00:00"}],
                {"x": {"stake": 10, "payout_rate": 0.8}}, starting_equity=100,
            )
        duplicate = [
            {"trace_id": "x", "result": "WIN", "result_integrity": "MATCH",
             "occurred_at": "2026-01-01T00:00:00Z"},
            {"trace_id": "x", "result": "LOSS", "result_integrity": "MATCH",
             "occurred_at": "2026-01-02T00:00:00Z"},
        ]
        with self.assertRaises(ValueError):
            summarize_paper_observations(
                duplicate, {"x": {"stake": 10, "payout_rate": 0.8}}, starting_equity=100,
            )

    def test_rejects_empty_and_invalid_starting_equity(self):
        with self.assertRaises(ValueError):
            summarize_trade_economics([], starting_equity=100)
        with self.assertRaises(ValueError):
            summarize_trade_economics([{"result": "WIN", "stake": 10, "payout_rate": 0.8}], starting_equity=0)


if __name__ == "__main__":
    unittest.main()
