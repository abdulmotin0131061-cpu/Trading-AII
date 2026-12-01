"""Honest trading outcome analytics from Guardian's verified outcome events.

Monetary expectancy, profit factor and equity drawdown require actual stake,
payout/return and account-equity data. They are deliberately reported as
unavailable when the source bot does not provide those values.
"""
from __future__ import annotations

from collections import defaultdict
from datetime import datetime
from typing import Any


DECISIVE = {"WIN", "LOSS"}


def _number(value: Any) -> float | None:
    try:
        result = float(value)
    except (TypeError, ValueError):
        return None
    return result if result == result and abs(result) != float("inf") else None


def _group_metrics(items: list[dict[str, Any]]) -> dict[str, Any]:
    wins = sum(1 for x in items if x["result"] == "WIN")
    losses = sum(1 for x in items if x["result"] == "LOSS")
    draws = sum(1 for x in items if x["result"] == "DRAW")
    decisive = wins + losses
    return {
        "verified_outcomes": len(items), "wins": wins, "losses": losses, "draws": draws,
        "decisive_trades": decisive,
        "win_rate_percent": round(wins / decisive * 100, 2) if decisive else None,
        "loss_rate_percent": round(losses / decisive * 100, 2) if decisive else None,
        "unit_expectancy_equal_win_loss_assumption": round((wins - losses) / decisive, 4) if decisive else None,
        "unit_expectancy_note": "Assumes +1 unit per WIN and -1 unit per LOSS; not monetary expectancy and not valid for variable binary-option payouts.",
    }


def _bucket(outcomes: list[dict[str, Any]], key: str) -> dict[str, Any]:
    groups: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for item in outcomes:
        value = item.get(key)
        if value not in (None, ""):
            groups[str(value)].append(item)
    return {name: _group_metrics(items) for name, items in sorted(groups.items())}


def analyze_verified_outcomes(events: list[dict[str, Any]]) -> dict[str, Any]:
    """Compute only metrics supported by verified outcome records."""
    outcomes: list[dict[str, Any]] = []
    for event in events:
        if event.get("component") != "outcome.verification":
            continue
        outputs = event.get("outputs") or {}
        result = str(outputs.get("result", "")).upper()
        if result not in {"WIN", "LOSS", "DRAW"}:
            continue
        inputs = event.get("inputs") or {}
        occurred = event.get("occurred_at")
        outcomes.append({
            "result": result,
            "symbol": event.get("symbol") or inputs.get("symbol"),
            "side": inputs.get("side"),
            "timeframe": event.get("timeframe") or inputs.get("timeframe"),
            "market_condition": inputs.get("market_condition") or outputs.get("market_condition"),
            "occurred_at": occurred,
            "stake": _number(inputs.get("stake")),
            "net_pnl": _number(outputs.get("net_pnl")),
            "equity_after": _number(outputs.get("equity_after")),
            "payout_ratio": _number(outputs.get("payout_ratio")),
        })

    summary = _group_metrics(outcomes)
    decisive = [x for x in outcomes if x["result"] in DECISIVE]
    # Consecutive streaks use event chronology, not database retrieval order.
    ordered = sorted(decisive, key=lambda x: str(x.get("occurred_at") or ""))
    longest = {"WIN": 0, "LOSS": 0}
    current_result, current_count = None, 0
    for item in ordered:
        result = item["result"]
        current_count = current_count + 1 if result == current_result else 1
        current_result = result
        longest[result] = max(longest[result], current_count)
    summary["longest_win_streak"] = longest["WIN"]
    summary["longest_loss_streak"] = longest["LOSS"]

    pnl_values = [x["net_pnl"] for x in outcomes]
    if outcomes and all(x is not None for x in pnl_values):
        gains = sum(x for x in pnl_values if x > 0)
        losses_abs = abs(sum(x for x in pnl_values if x < 0))
        summary["net_pnl"] = round(sum(pnl_values), 8)
        summary["profit_factor"] = round(gains / losses_abs, 6) if losses_abs else (None if gains == 0 else "infinite")
        equity = 0.0
        peak = 0.0
        max_drawdown = 0.0
        for pnl in pnl_values:
            equity += pnl
            peak = max(peak, equity)
            max_drawdown = max(max_drawdown, peak - equity)
        summary["max_drawdown_in_recorded_pnl_units"] = round(max_drawdown, 8)
        summary["monetary_metrics_status"] = "COMPUTED_FROM_RECORDED_NET_PNL"
    else:
        summary["net_pnl"] = None
        summary["profit_factor"] = None
        summary["max_drawdown_in_recorded_pnl_units"] = None
        summary["monetary_metrics_status"] = "UNAVAILABLE: outcome events do not consistently include net_pnl"
    summary["expectancy"] = None
    summary["expectancy_status"] = "UNAVAILABLE: true expectancy requires per-trade monetary net P&L or stake and payout"
    summary["sample_sufficiency"] = {
        "minimum_for_descriptive_performance_alert": 10,
        "meets_minimum": len(decisive) >= 10,
        "note": "Descriptive sample size only; not statistical proof or a prediction.",
    }
    summary["by_asset"] = _bucket(outcomes, "symbol")
    summary["by_direction"] = _bucket(outcomes, "side")
    summary["by_timeframe"] = _bucket(outcomes, "timeframe")
    summary["by_market_condition"] = _bucket(outcomes, "market_condition")
    summary["data_quality"] = {
        "verified_outcome_count": len(outcomes),
        "decisive_outcome_count": len(decisive),
        "outcomes_missing_symbol": sum(1 for x in outcomes if not x["symbol"]),
        "outcomes_missing_side": sum(1 for x in outcomes if not x["side"]),
        "outcomes_missing_timestamp": sum(1 for x in outcomes if not x["occurred_at"]),
        "monetary_return_coverage": round(sum(1 for x in pnl_values if x is not None) / len(outcomes), 4) if outcomes else 0.0,
    }
    return summary
