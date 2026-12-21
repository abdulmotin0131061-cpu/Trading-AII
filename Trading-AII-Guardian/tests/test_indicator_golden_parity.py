"""Golden indicator formula parity tests against the pinned Trading-AII source.

Source reference: main.py snapshot 39d610b47604f93574171cc9d8224f8980417602.
The source module is never imported: it initializes credentials, DB pools and
runtime services. These tests compare deterministic pure formulas only.
"""
import math
import unittest

from guardian.indicators import (
    bollinger_series,
    vwap_series,
    wilder_adx_components,
)

SOURCE_COMMIT = "39d610b47604f93574171cc9d8224f8980417602"


def source_adx(high, low, close, period=14):
    """Test-only transcription of main.py::_wilder_adx_components."""
    if len(high) < 2 * period + 2:
        return math.nan, math.nan, math.nan
    previous_close = close[:-1]
    tr = [
        max(high[i] - low[i],
            abs(high[i] - previous_close[i - 1]),
            abs(low[i] - previous_close[i - 1]))
        for i in range(1, len(high))
    ]
    up = [high[i] - high[i - 1] for i in range(1, len(high))]
    down = [low[i - 1] - low[i] for i in range(1, len(low))]
    plus_dm = [u if u > d and u > 0 else 0.0 for u, d in zip(up, down)]
    minus_dm = [d if d > u and d > 0 else 0.0 for u, d in zip(up, down)]
    atr_sm, plus_sm, minus_sm = sum(tr[:period]), sum(plus_dm[:period]), sum(minus_dm[:period])
    dx_values, plus_di_values, minus_di_values = [], [], []
    for i in range(period, len(tr)):
        atr_sm = atr_sm - atr_sm / period + tr[i]
        plus_sm = plus_sm - plus_sm / period + plus_dm[i]
        minus_sm = minus_sm - minus_sm / period + minus_dm[i]
        if atr_sm <= 0:
            continue
        plus_di = 100.0 * plus_sm / atr_sm
        minus_di = 100.0 * minus_sm / atr_sm
        total = plus_di + minus_di
        dx_values.append(100.0 * abs(plus_di - minus_di) / total if total > 0 else 0.0)
        plus_di_values.append(plus_di)
        minus_di_values.append(minus_di)
    if len(dx_values) < period:
        return math.nan, math.nan, math.nan
    adx = sum(dx_values[:period]) / period
    for value in dx_values[period:]:
        adx = ((period - 1) * adx + value) / period
    return adx, plus_di_values[-1], minus_di_values[-1]


def source_bollinger(close, period=20, multiplier=2.0):
    window = close[-period:]
    middle = sum(window) / period
    std = math.sqrt(sum((x - middle) ** 2 for x in window) / period)
    upper, lower = middle + multiplier * std, middle - multiplier * std
    width = max(upper - lower, 1e-12)
    position = (close[-1] - lower) / width
    previous, price = close[-2], close[-1]
    if price <= lower and price >= previous:
        signal, strength = "BUY", .82
    elif price >= upper and price <= previous:
        signal, strength = "SELL", .82
    elif position > .80 and price > previous and price > middle:
        signal, strength = "BUY", .55
    elif position < .20 and price < previous and price < middle:
        signal, strength = "SELL", .55
    else:
        signal, strength = "HOLD", 0.0
    return middle, std, upper, lower, position, signal, strength


def source_vwap(high, low, close, raw_volume):
    # Source: pd.to_numeric(errors="coerce").fillna(0.0); negatives remain.
    volume = [0.0 if x is None or not math.isfinite(float(x)) else float(x)
              for x in raw_volume]
    total = sum(volume)
    if total <= 0:
        return None, None, "HOLD", 0.0
    typical = [(h + l + c) / 3.0 for h, l, c in zip(high, low, close)]
    weighted_sum = sum(p * v for p, v in zip(typical, volume))
    value = weighted_sum / total
    price = close[-1]
    distance = (price - value) / max(abs(value), 1e-12)
    signal = "BUY" if price > value else "SELL" if price < value else "HOLD"
    strength = min(1.0, .60 + abs(distance) * 20) if signal != "HOLD" else 0.0
    return value, distance, signal, strength


class IndicatorGoldenParityTests(unittest.TestCase):
    def test_reference_commit_is_pinned(self):
        self.assertEqual(len(SOURCE_COMMIT), 40)

    def test_adx_matches_source_intermediary_smoothing_result(self):
        high = [1.105 + i * .0007 + (i % 4) * .00013 for i in range(90)]
        low = [value - .0012 - (i % 3) * .00007 for i, value in enumerate(high)]
        close = [(h + l) / 2 + ((i % 5) - 2) * .00008
                 for i, (h, l) in enumerate(zip(high, low))]
        expected = source_adx(high, low, close, period=14)
        actual = wilder_adx_components(high, low, close, period=14)
        for got, want in zip(actual, expected):
            self.assertAlmostEqual(got, want, places=11)

    def test_adx_source_minimum_history_and_zero_directional_movement(self):
        high = [10.0] * 31
        low = [9.0] * 31
        close = [9.5] * 31
        expected = source_adx(high, low, close, period=14)
        actual = wilder_adx_components(high, low, close, period=14)
        for got, want in zip(actual, expected):
            self.assertAlmostEqual(got, want, places=12)
        self.assertEqual(wilder_adx_components(high[:29], low[:29], close[:29], 14),
                         (None, None, None))

    def test_bollinger_matches_source_population_std_and_decision_rules(self):
        close = [1.1 + i * .0003 + ((i % 7) - 3) * .00011 for i in range(35)]
        expected = source_bollinger(close, period=20, multiplier=2)
        actual = bollinger_series(close, period=20, multiplier=2)
        for key, want in zip(("middle", "std", "upper", "lower", "position"), expected[:5]):
            self.assertAlmostEqual(actual[key], want, places=12)
        self.assertEqual((actual["signal"], actual["strength"]), expected[5:])

    def test_bollinger_flat_window_uses_source_width_epsilon(self):
        close = [5.0] * 20
        expected = source_bollinger(close)
        actual = bollinger_series(close)
        self.assertEqual(actual["position"], expected[4])
        self.assertEqual(actual["signal"], expected[5])
        self.assertEqual(actual["strength"], expected[6])

    def test_vwap_matches_source_weighted_typical_price_and_volume_cleanup(self):
        high = [11.0, 12.0, 13.0, 14.0]
        low = [9.0, 10.0, 11.0, 12.0]
        close = [10.0, 11.0, 12.0, 13.5]
        volume = [3.0, None, -0.5, 2.0]
        expected = source_vwap(high, low, close, volume)
        actual = vwap_series(high, low, close, volume)
        self.assertAlmostEqual(actual["vwap"], expected[0], places=12)
        self.assertAlmostEqual(actual["distance"], expected[1], places=12)
        self.assertEqual((actual["signal"], actual["strength"]), expected[2:])

    def test_vwap_nonpositive_total_volume_matches_source_unavailable_gate(self):
        result = vwap_series([2.0, 3.0], [1.0, 2.0], [1.5, 2.5], [0.0, None])
        self.assertEqual(result["status"], "UNAVAILABLE")
        self.assertEqual(result["signal"], "HOLD")
        self.assertEqual(result["strength"], 0.0)


if __name__ == "__main__":
    unittest.main()
