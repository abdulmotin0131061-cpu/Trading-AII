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


def wilder_adx_components(
    high: Iterable[float], low: Iterable[float], close: Iterable[float], period: int = 14
) -> tuple[float | None, float | None, float | None]:
    """Mirror source _wilder_adx_components, including its minimum-history gate."""
    highs = _finite_series(high, "high")
    lows = _finite_series(low, "low")
    closes = _finite_series(close, "close")
    if len(highs) != len(lows) or len(highs) != len(closes):
        raise ValueError("high, low and close must have equal lengths")
    if isinstance(period, bool) or not isinstance(period, int) or period < 1:
        raise ValueError("period must be a positive integer")
    if any(h < l for h, l in zip(highs, lows)):
        raise ValueError("high cannot be below low")
    if len(highs) < 2 * period + 2:
        return None, None, None

    tr, plus_dm, minus_dm = [], [], []
    for i in range(1, len(highs)):
        tr.append(max(
            highs[i] - lows[i],
            abs(highs[i] - closes[i - 1]),
            abs(lows[i] - closes[i - 1]),
        ))
        up = highs[i] - highs[i - 1]
        down = lows[i - 1] - lows[i]
        plus_dm.append(up if up > down and up > 0 else 0.0)
        minus_dm.append(down if down > up and down > 0 else 0.0)

    atr_sm = sum(tr[:period])
    plus_sm = sum(plus_dm[:period])
    minus_sm = sum(minus_dm[:period])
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
        dx = 100.0 * abs(plus_di - minus_di) / total if total > 0 else 0.0
        dx_values.append(dx)
        plus_di_values.append(plus_di)
        minus_di_values.append(minus_di)
    if len(dx_values) < period:
        return None, None, None
    adx = sum(dx_values[:period]) / period
    for value in dx_values[period:]:
        adx = ((period - 1) * adx + value) / period
    return adx, plus_di_values[-1], minus_di_values[-1]


def bollinger_series(
    close: Iterable[float], period: int = 20, multiplier: float = 2.0
) -> dict[str, float | str]:
    """Mirror source Bollinger bands using population standard deviation (ddof=0)."""
    values = _finite_series(close, "close")
    if isinstance(period, bool) or not isinstance(period, int) or period < 1:
        raise ValueError("period must be a positive integer")
    if not isfinite(float(multiplier)) or multiplier < 0:
        raise ValueError("multiplier must be finite and non-negative")
    if len(values) < period:
        return {"status": "UNAVAILABLE"}
    window = values[-period:]
    middle = sum(window) / period
    variance = sum((value - middle) ** 2 for value in window) / period
    std = variance ** 0.5
    upper = middle + multiplier * std
    lower = middle - multiplier * std
    width = max(upper - lower, 1e-12)
    position = (values[-1] - lower) / width
    previous = values[-2] if len(values) >= 2 else values[-1]
    price = values[-1]
    if price <= lower and price >= previous:
        signal, strength = "BUY", 0.82
    elif price >= upper and price <= previous:
        signal, strength = "SELL", 0.82
    elif position > 0.80 and price > previous and price > middle:
        signal, strength = "BUY", 0.55
    elif position < 0.20 and price < previous and price < middle:
        signal, strength = "SELL", 0.55
    else:
        signal, strength = "HOLD", 0.0
    return {
        "status": "AVAILABLE", "middle": middle, "std": std,
        "upper": upper, "lower": lower, "position": position,
        "signal": signal, "strength": strength,
    }


def vwap_series(
    high: Iterable[float], low: Iterable[float], close: Iterable[float],
    volume: Iterable[float | None],
) -> dict[str, float | str]:
    """Mirror source VWAP: invalid volume -> 0, negative values retained."""
    highs = _finite_series(high, "high")
    lows = _finite_series(low, "low")
    closes = _finite_series(close, "close")
    raw_volume = list(volume)
    if not (len(highs) == len(lows) == len(closes) == len(raw_volume)):
        raise ValueError("OHLCV series must have equal lengths")
    clean_volume = []
    for value in raw_volume:
        try:
            numeric = float(value)
        except (TypeError, ValueError):
            numeric = 0.0
        clean_volume.append(numeric if isfinite(numeric) else 0.0)
    total = sum(clean_volume)
    if total <= 0:
        return {"status": "UNAVAILABLE", "signal": "HOLD", "strength": 0.0}
    typical = [(h + l + c) / 3.0 for h, l, c in zip(highs, lows, closes)]
    weighted = sum(price * vol for price, vol in zip(typical, clean_volume))
    vwap = weighted / total
    price = closes[-1]
    distance = (price - vwap) / max(abs(vwap), 1e-12)
    if price > vwap:
        signal = "BUY"
    elif price < vwap:
        signal = "SELL"
    else:
        signal = "HOLD"
    strength = min(1.0, 0.60 + abs(distance) * 20) if signal != "HOLD" else 0.0
    return {
        "status": "AVAILABLE", "vwap": vwap, "price": price,
        "distance": distance, "total_volume": total,
        "signal": signal, "strength": strength,
    }


def calculate_indicator_snapshot(
    high: Iterable[float], low: Iterable[float], close: Iterable[float],
    volume: Iterable[float | None], *,
    rsi_period: int = 14, atr_period: int = 14, adx_period: int = 14,
    bollinger_period: int = 20,
) -> dict[str, object]:
    """Build one deterministic, intermediate-rich indicator snapshot for replay.

    This is an offline aggregator only. It never fetches candles, sends orders,
    or imports the live source bot.
    """
    highs = _finite_series(high, "high")
    lows = _finite_series(low, "low")
    closes = _finite_series(close, "close")
    volumes = list(volume)
    if not (len(highs) == len(lows) == len(closes) == len(volumes)):
        raise ValueError("OHLCV series must have equal lengths")
    true_range, atr = simple_atr_series(highs, lows, closes, atr_period)
    adx, plus_di, minus_di = wilder_adx_components(highs, lows, closes, adx_period)
    return {
        "rsi": wilder_rsi_series(closes, rsi_period),
        "atr": atr,
        "true_range": true_range,
        "adx": {"adx": adx, "plus_di": plus_di, "minus_di": minus_di},
        "ema": ema_cross_series(closes),
        "macd": macd_series(closes),
        "bollinger": bollinger_series(closes, bollinger_period),
        "vwap": vwap_series(highs, lows, closes, volumes),
        "metadata": {
            "row_count": len(closes),
            "rsi_period": rsi_period,
            "atr_period": atr_period,
            "adx_period": adx_period,
            "bollinger_period": bollinger_period,
            "live_trading_enabled": False,
        },
    }
