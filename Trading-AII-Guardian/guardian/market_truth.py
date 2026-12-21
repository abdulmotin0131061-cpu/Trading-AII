"""Independent market-direction labels for paired strategy evaluation."""
from __future__ import annotations

import math


def classify_market_direction(
    entry_price: float, exit_price: float, *, neutral_threshold_bps: float = 0.0
) -> str:
    """Return UP, DOWN or FLAT from independently aligned prices.

    neutral_threshold_bps is a non-negative absolute return threshold in basis
    points. Movement at or below the threshold is classified as FLAT.
    """
    try:
        entry = float(entry_price)
        exit_value = float(exit_price)
        threshold = float(neutral_threshold_bps)
    except (TypeError, ValueError):
        raise ValueError("prices and threshold must be numeric") from None
    if not all(math.isfinite(value) for value in (entry, exit_value, threshold)):
        raise ValueError("prices and threshold must be finite")
    if entry <= 0 or exit_value <= 0 or threshold < 0:
        raise ValueError("prices must be positive and threshold non-negative")
    movement_bps = (exit_value - entry) / entry * 10000.0
    if abs(movement_bps) <= threshold + 1e-9:
        return "FLAT"
    return "UP" if movement_bps > 0 else "DOWN"
