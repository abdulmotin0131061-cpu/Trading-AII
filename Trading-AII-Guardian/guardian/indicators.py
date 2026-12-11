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


def exponential_moving_average(values: Iterable[float], span: int) -> list[float]:
    """Mirror pandas ewm(span=span, adjust=False) with its first-value seed."""
    prices = _finite_series(values, "values")
    if isinstance(span, bool) or not isinstance(span, int) or span < 1:
        raise ValueError("span must be a positive integer")
    alpha = 2.0 / (span + 1.0)
    result = [prices[0]]
    current = prices[0]
    for value in prices[1:]:
        current = alpha * value + (1.0 - alpha) * current
        result.append(current)
    return result


def ema_cross_series(
    close: Iterable[float], fast_span: int = 5, slow_span: int = 13
) -> dict[str, float | bool | str]:
    """Return the source EMA5/EMA13 current/previous spread and opinion."""
    prices = _finite_series(close, "close")
    if len(prices) < 2:
        raise ValueError("at least two close prices are required")
    if fast_span >= slow_span:
        raise ValueError("fast_span must be smaller than slow_span")
    fast = exponential_moving_average(prices, fast_span)
    slow = exponential_moving_average(prices, slow_span)
    current = fast[-1] - slow[-1]
    previous = fast[-2] - slow[-2]
    if current > 0:
        signal, strength = "BUY", 1.0 if previous <= 0 else 0.65
    elif current < 0:
        signal, strength = "SELL", 1.0 if previous >= 0 else 0.65
    else:
        signal, strength = "HOLD", 0.0
    return {
        "current_spread": current,
        "previous_spread": previous,
        "bullish_cross": current > 0 and previous <= 0,
        "bearish_cross": current < 0 and previous >= 0,
        "signal": signal,
        "strength": strength,
    }


def macd_series(
    close: Iterable[float],
    fast_span: int = 12,
    slow_span: int = 26,
    signal_span: int = 9,
) -> dict[str, list[float] | float | bool | str]:
    """Mirror source MACD EMA lines, signal EMA and histogram."""
    prices = _finite_series(close, "close")
    if len(prices) < 2:
        raise ValueError("at least two close prices are required")
    if min(fast_span, slow_span, signal_span) < 1:
        raise ValueError("MACD spans must be positive integers")
    if any(isinstance(x, bool) or not isinstance(x, int)
           for x in (fast_span, slow_span, signal_span)):
        raise ValueError("MACD spans must be positive integers")
    if fast_span >= slow_span:
        raise ValueError("fast_span must be smaller than slow_span")
    fast = exponential_moving_average(prices, fast_span)
    slow = exponential_moving_average(prices, slow_span)
    line = [a - b for a, b in zip(fast, slow)]
    signal_line = exponential_moving_average(line, signal_span)
    histogram = [a - b for a, b in zip(line, signal_line)]
    current, previous = histogram[-1], histogram[-2]
    if current > 0:
        strength = 1.0 if previous <= 0 else (0.72 if current > previous else 0.62)
        decision = "BUY"
    elif current < 0:
        strength = 1.0 if previous >= 0 else (0.72 if current < previous else 0.62)
        decision = "SELL"
    else:
        strength, decision = 0.0, "HOLD"
    return {
        "ema_fast": fast,
        "ema_slow": slow,
        "macd_line": line,
        "signal_line": signal_line,
        "histogram": histogram,
        "current_histogram": current,
        "previous_histogram": previous,
        "bullish_cross": current > 0 and previous <= 0,
        "bearish_cross": current < 0 and previous >= 0,
        "signal": decision,
        "strength": strength,
    }
