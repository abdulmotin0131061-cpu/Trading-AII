import unittest

from guardian.indicators import simple_atr_series, wilder_rsi_series


class PureIndicatorTests(unittest.TestCase):
    def test_rsi_warmup_and_upward_series(self):
        values = wilder_rsi_series([1, 2, 3, 4, 5], period=3)
        self.assertEqual(values[:3], [None, None, None])
        self.assertEqual(values[3:], [100.0, 100.0])

    def test_rsi_flat_series_uses_source_flat_window_override(self):
        values = wilder_rsi_series([5, 5, 5, 5], period=2)
        self.assertEqual(values, [None, None, 50.0, 50.0])

    def test_rsi_downward_series(self):
        values = wilder_rsi_series([5, 4, 3, 2], period=2)
        self.assertEqual(values[2:], [0.0, 0.0])

    def test_rsi_mixed_series_has_expected_wilder_ewm(self):
        values = wilder_rsi_series([10, 11, 10, 12], period=2)
        self.assertAlmostEqual(values[2], 50.0)
        self.assertAlmostEqual(values[3], 83.33333333333333)

    def test_rsi_rejects_invalid_period_and_nonfinite_input(self):
        for period in (0, -1, True, 1.5):
            with self.subTest(period=period), self.assertRaises(ValueError):
                wilder_rsi_series([1, 2, 3], period=period)
        with self.assertRaises(ValueError):
            wilder_rsi_series([1, float("nan"), 3], period=2)

    def test_atr_true_range_and_simple_rolling_mean(self):
        tr, atr = simple_atr_series(
            high=[10, 12, 13, 12],
            low=[8, 9, 11, 10],
            close=[9, 11, 12, 11],
            period=2,
        )
        self.assertEqual(tr, [2.0, 3.0, 2.0, 2.0])
        self.assertEqual(atr, [None, 2.5, 2.5, 2.0])

    def test_atr_rejects_bad_ohlc_and_lengths(self):
        with self.assertRaises(ValueError):
            simple_atr_series([10, 9], [8], [9, 8], period=1)
        with self.assertRaises(ValueError):
            simple_atr_series([7], [8], [8], period=1)
        with self.assertRaises(ValueError):
            simple_atr_series([10], [8], [0], period=1)


    def test_ema_adjust_false_matches_recursive_formula(self):
        from guardian.indicators import exponential_moving_average
        values = exponential_moving_average([10, 12, 14], span=3)
        self.assertEqual(values, [10.0, 11.0, 12.5])

    def test_ema_cross_reports_source_strength_rules(self):
        from guardian.indicators import ema_cross_series
        result = ema_cross_series([10, 9, 8, 12, 13], fast_span=2, slow_span=3)
        self.assertEqual(result["signal"], "BUY")
        self.assertEqual(result["strength"], 0.65)
        self.assertGreater(result["current_spread"], 0.0)
        self.assertGreater(result["previous_spread"], 0.0)

    def test_macd_series_returns_all_formula_stages(self):
        from guardian.indicators import macd_series
        result = macd_series(
            [1, 2, 3, 2, 4, 5, 4, 6], fast_span=3, slow_span=5, signal_span=2
        )
        for key in ("ema_fast", "ema_slow", "macd_line", "signal_line", "histogram"):
            self.assertEqual(len(result[key]), 8)
        self.assertAlmostEqual(
            result["current_histogram"],
            result["histogram"][-1],
        )
        self.assertIn(result["signal"], {"BUY", "SELL", "HOLD"})

    def test_ema_macd_reject_invalid_parameters(self):
        from guardian.indicators import ema_cross_series, exponential_moving_average, macd_series
        with self.assertRaises(ValueError):
            exponential_moving_average([1, 2], span=0)
        with self.assertRaises(ValueError):
            ema_cross_series([1], fast_span=2, slow_span=3)
        with self.assertRaises(ValueError):
            ema_cross_series([1, 2], fast_span=13, slow_span=5)
        with self.assertRaises(ValueError):
            macd_series([1, 2], fast_span=12, slow_span=12)
        with self.assertRaises(ValueError):
            macd_series([1, 2], fast_span=1.5, slow_span=3, signal_span=2)


    def test_adx_components_insufficient_gate_and_finite_trend(self):
        from guardian.indicators import wilder_adx_components
        self.assertEqual(
            wilder_adx_components([2, 3, 4], [1, 2, 3], [1.5, 2.5, 3.5], period=1),
            (None, None, None),
        )
        high = [10 + i * 1.5 for i in range(10)]
        low = [h - 1 for h in high]
        close = [(h + l) / 2 for h, l in zip(high, low)]
        adx, plus_di, minus_di = wilder_adx_components(high, low, close, period=2)
        self.assertIsNotNone(adx)
        self.assertAlmostEqual(adx, 100.0, places=10)
        self.assertAlmostEqual(plus_di, 120.0, places=10)
        self.assertAlmostEqual(minus_di, 0.0, places=10)

    def test_adx_rejects_bad_series(self):
        from guardian.indicators import wilder_adx_components
        with self.assertRaises(ValueError):
            wilder_adx_components([2, 1], [1, 2], [1.5, 1.5], period=1)

    def test_bollinger_population_standard_deviation_and_warmup(self):
        from guardian.indicators import bollinger_series
        self.assertEqual(bollinger_series([1, 2], period=3)["status"], "UNAVAILABLE")
        result = bollinger_series([1, 2, 3, 4], period=4)
        self.assertAlmostEqual(result["middle"], 2.5)
        self.assertAlmostEqual(result["std"], (1.25) ** 0.5)
        self.assertAlmostEqual(result["upper"], 2.5 + 2 * (1.25) ** 0.5)

    def test_vwap_sanitizes_invalid_volume_and_reports_direction(self):
        from guardian.indicators import vwap_series
        result = vwap_series(
            [11, 12, 13], [9, 10, 11], [10, 11, 12], [1, None, 3]
        )
        expected = (((10 + 9 + 11) / 3) * 1 + ((13 + 11 + 12) / 3) * 3) / 4
        self.assertAlmostEqual(result["vwap"], expected)
        self.assertEqual(result["signal"], "BUY")

        negative_volume = vwap_series(
            [11, 12], [9, 10], [10, 11], [3, -1]
        )
        expected_negative = (((11 + 9 + 10) / 3) * 3 + ((12 + 10 + 11) / 3) * -1) / 2
        self.assertAlmostEqual(negative_volume["vwap"], expected_negative)
        unavailable = vwap_series([2], [1], [1.5], [0])
        self.assertEqual(unavailable["status"], "UNAVAILABLE")


    def test_reference_parity_for_rsi_atr_ema_macd_and_bollinger(self):
        from math import sqrt
        from guardian.indicators import (
            bollinger_series, exponential_moving_average, macd_series,
            simple_atr_series, wilder_rsi_series,
        )

        close = [1.101, 1.104, 1.099, 1.108, 1.111, 1.107, 1.115, 1.119,
                 1.116, 1.123, 1.121, 1.127, 1.130, 1.126, 1.134, 1.139,
                 1.136, 1.142, 1.145, 1.141, 1.149, 1.153, 1.150]
        period = 5
        gains = [max(close[i] - close[i - 1], 0.0) for i in range(1, len(close))]
        losses = [max(close[i - 1] - close[i], 0.0) for i in range(1, len(close))]
        avg_gain, avg_loss = gains[0], losses[0]
        expected_rsi = [None] * len(close)
        for i in range(1, len(gains)):
            avg_gain += (gains[i] - avg_gain) / period
            avg_loss += (losses[i] - avg_loss) / period
            if i + 1 >= period:
                if avg_loss == 0 and avg_gain > 0:
                    expected_rsi[i + 1] = 100.0
                elif avg_loss == 0 and avg_gain == 0:
                    expected_rsi[i + 1] = 50.0
                else:
                    expected_rsi[i + 1] = 100.0 - 100.0 / (1.0 + avg_gain / avg_loss)
        actual_rsi = wilder_rsi_series(close, period=period)
        for actual, expected in zip(actual_rsi, expected_rsi):
            if expected is None:
                self.assertIsNone(actual)
            else:
                self.assertAlmostEqual(actual, expected, places=10)

        high = [value + 0.004 for value in close]
        low = [value - 0.003 for value in close]
        expected_tr = []
        for i in range(len(close)):
            if i == 0:
                expected_tr.append(high[i] - low[i])
            else:
                expected_tr.append(max(
                    high[i] - low[i], abs(high[i] - close[i - 1]),
                    abs(low[i] - close[i - 1]),
                ))
        actual_tr, actual_atr = simple_atr_series(high, low, close, period=period)
        self.assertEqual(actual_tr, expected_tr)
        for i, actual in enumerate(actual_atr):
            if i < period - 1:
                self.assertIsNone(actual)
            else:
                self.assertAlmostEqual(actual, sum(expected_tr[i-period+1:i+1]) / period, places=12)

        def reference_ema(values, span):
            alpha = 2.0 / (span + 1.0)
            result = [values[0]]
            for value in values[1:]:
                result.append(alpha * value + (1.0 - alpha) * result[-1])
            return result

        for span in (5, 13, 12, 26, 9):
            expected = reference_ema(close, span)
            actual = exponential_moving_average(close, span)
            for left, right in zip(actual, expected):
                self.assertAlmostEqual(left, right, places=12)

        macd = macd_series(close)
        line = [a - b for a, b in zip(reference_ema(close, 12), reference_ema(close, 26))]
        signal = reference_ema(line, 9)
        self.assertAlmostEqual(macd["current_histogram"], line[-1] - signal[-1], places=12)

        window = close[-20:]
        middle = sum(window) / len(window)
        std = sqrt(sum((value - middle) ** 2 for value in window) / len(window))
        bands = bollinger_series(close, period=20, multiplier=2)
        self.assertAlmostEqual(bands["middle"], middle, places=12)
        self.assertAlmostEqual(bands["std"], std, places=12)


if __name__ == "__main__":
    unittest.main()
