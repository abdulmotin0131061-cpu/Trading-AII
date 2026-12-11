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


if __name__ == "__main__":
    unittest.main()
