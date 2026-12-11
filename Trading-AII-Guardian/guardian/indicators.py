"""Pure, dependency-light indicator formula primitives for Guardian replay.

These functions are separately implemented from main.py and are not wired into
live signal generation. Their documented source formulas are mirrored for
offline replay and parity tests; a passing unit test is not a proof of complete
runtime equivalence.
"""
from __future__ import annotations

from math import isfinite
from typing import Iterable


def _finite_series(values: Iterable[float], name: str) -> list[float]:
    try:
        result = [float(value) for value in values]
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{name} must contain only finite numeric values") from exc
    if not result or not all(isfinite(value) for value in result):
        raise ValueError(f"{name} must be non-empty and finite")
    return result


def wilder_rsi_series(prices: Iterable[float], period: int = 14) -> list[float | None]:
    """Mirror source RSI: EWM(alpha=1/period, adjust=False, min_periods=period).

    Output is aligned with input prices. The first price has no delta and the
    first visible RSI is at index period. Flat windows use RSI=50; a window
    with gains and zero losses uses RSI=100.
    """
    values = _finite_series(prices, "prices")
    if isinstance(period, bool) or not isinstance(period, int) or period < 1:
        raise ValueError("period must be a positive integer")
    if len(values) < period + 1:
        return [None] * len(values)

    deltas = [values[i] - values[i - 1] for i in range(1, len(values))]
    gains = [max(delta, 0.0) for delta in deltas]
    losses = [max(-delta, 0.0) for delta in deltas]

    avg_gain = gains[0]
    avg_loss = losses[0]
    result: list[float | None] = [None] * len(values)
    for delta_index in range(len(deltas)):
        if delta_index > 0:
            avg_gain += (gains[delta_index] - avg_gain) / period
            avg_loss += (losses[delta_index] - avg_loss) / period
        if delta_index + 1 < period:
            continue
        if avg_loss == 0.0 and avg_gain > 0.0:
            value = 100.0
        elif avg_loss == 0.0 and avg_gain == 0.0:
            value = 50.0
        else:
            relative_strength = avg_gain / avg_loss
            value = 100.0 - (100.0 / (1.0 + relative_strength))
        result[delta_index + 1] = value
    return result


def simple_atr_series(
    high: Iterable[float],
    low: Iterable[float],
    close: Iterable[float],
    period: int = 14,
) -> tuple[list[float], list[float | None]]:
    """Mirror source ATR: row-wise true range then a simple rolling mean.

    The first row uses high-low because the source pandas row-wise max skips
    the unavailable previous-close terms. ATR is None until a full rolling
    window is available.
    """
    highs = _finite_series(high, "high")
    lows = _finite_series(low, "low")
    closes = _finite_series(close, "close")
    if len(highs) != len(lows) or len(highs) != len(closes):
        raise ValueError("high, low and close must have equal lengths")
    if isinstance(period, bool) or not isinstance(period, int) or period < 1:
        raise ValueError("period must be a positive integer")
    for index, (h, l, c) in enumerate(zip(highs, lows, closes)):
        if h < l:
            raise ValueError(f"high is below low at index {index}")
        if c <= 0 or h <= 0 or l <= 0:
            raise ValueError(f"OHLC prices must be positive at index {index}")

    true_range: list[float] = []
    for index, (h, l) in enumerate(zip(highs, lows)):
        if index == 0:
            tr = h - l
        else:
            previous_close = closes[index - 1]
            tr = max(h - l, abs(h - previous_close), abs(l - previous_close))
        true_range.append(tr)

    atr: list[float | None] = [None] * len(true_range)
    for index in range(period - 1, len(true_range)):
        window = true_range[index - period + 1:index + 1]
        atr[index] = sum(window) / period
    return true_range, atr
