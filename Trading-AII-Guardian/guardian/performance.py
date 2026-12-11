"""Honest trading outcome analytics from Guardian's verified outcome events.

Monetary expectancy, profit factor and equity drawdown require actual stake,
payout/return and account-equity data. They are deliberately reported as
unavailable when the source bot does not provide those values.
"""
from __future__ import annotations

from collections import defaultdict
from math import sqrt
from datetime import datetime, timezone
from typing import Any
from zoneinfo import ZoneInfo


DECISIVE = {"WIN", "LOSS"}


def _number(value: Any) -> float | None:
    try:
        result = float(value)
    except (TypeError, ValueError):
        return None
    return result if result == result and abs(result) != float("inf") else None


def _utc_sort_key(value: Any) -> datetime:
    try:
        stamp = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        if stamp.tzinfo is None:
            stamp = stamp.replace(tzinfo=timezone.utc)
        return stamp.astimezone(timezone.utc)
    except (TypeError, ValueError):
        return datetime.min.replace(tzinfo=timezone.utc)


def _wilson_interval(successes: int, trials: int, z: float = 1.959963984540054) -> list[float] | None:
    """Two-sided Wilson score interval; stable even for 0% and 100% samples."""
    if trials <= 0:
        return None
    proportion = successes / trials
    z2 = z * z
    denominator = 1.0 + z2 / trials
    centre = (proportion + z2 / (2.0 * trials)) / denominator
    margin = (z * sqrt((proportion * (1.0 - proportion) / trials)
                       + z2 / (4.0 * trials * trials))) / denominator
    return [round(max(0.0, centre - margin) * 100, 2),
            round(min(1.0, centre + margin) * 100, 2)]


def _group_metrics(items: list[dict[str, Any]]) -> dict[str, Any]:
    wins = sum(1 for x in items if x["result"] == "WIN")
    losses = sum(1 for x in items if x["result"] == "LOSS")
    draws = sum(1 for x in items if x["result"] == "DRAW")
    decisive = wins + losses
    win_rate = round(wins / decisive * 100, 2) if decisive else None
    loss_rate = round(losses / decisive * 100, 2) if decisive else None
    return {
        "verified_outcomes": len(items), "wins": wins, "losses": losses, "draws": draws,
        "decisive_trades": decisive,
        "win_rate_percent": win_rate,
        "loss_rate_percent": loss_rate,
        "win_rate_wilson_95_ci_percent": _wilson_interval(wins, decisive),
        "confidence_interval_method": "Wilson score interval, two-sided 95%; descriptive uncertainty, not a forecast",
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
        score = _number(inputs.get("indicator_confidence"))
        score_band = (
            "LOW_SCORE_BELOW_40" if score is not None and score < 40 else
            "MEDIUM_SCORE_40_TO_59" if score is not None and score < 60 else
            "HIGH_SCORE_60_PLUS" if score is not None else None
        )
        outcomes.append({
            "result": result,
            "symbol": event.get("symbol") or inputs.get("symbol"),
            "side": inputs.get("side"),
            "timeframe": event.get("timeframe") or inputs.get("timeframe"),
            "market_condition": inputs.get("market_condition") or outputs.get("market_condition"),
            "market_regime": inputs.get("market_regime") or outputs.get("market_regime"),
            "volatility_state": inputs.get("volatility_state") or outputs.get("volatility_state"),
            "signal_score": score,
            "signal_score_band": score_band,
            "ml_status": inputs.get("ml_status"),
            "historical_evidence_status": inputs.get("historical_evidence_status"),
            "occurred_at": occurred,
            "entry_time": inputs.get("entry_time") or occurred,
            "stake": _number(inputs.get("stake")),
            "net_pnl": _number(outputs.get("net_pnl")),
            "equity_after": _number(outputs.get("equity_after")),
            "payout_ratio": _number(outputs.get("payout_ratio")),
            "strategy": inputs.get("strategy") or outputs.get("strategy"),
        })
        try:
            from datetime import datetime
            stamp = datetime.fromisoformat(str(outcomes[-1].get("entry_time")).replace("Z", "+00:00"))
            if stamp.tzinfo is not None:
                item_hour = stamp.astimezone(ZoneInfo("Asia/Dhaka")).hour
                outcomes[-1]["dhaka_hour_bucket"] = (
                    "00-05" if item_hour < 6 else
                    "06-11" if item_hour < 12 else
                    "12-17" if item_hour < 18 else "18-23"
                )
        except (TypeError, ValueError):
            pass

    summary = _group_metrics(outcomes)
    decisive = [x for x in outcomes if x["result"] in DECISIVE]
    # Consecutive streaks use event chronology, not database retrieval order.
    ordered = sorted(outcomes, key=lambda x: _utc_sort_key(x.get("occurred_at")))
    longest = {"WIN": 0, "LOSS": 0}
    current_result, current_count = None, 0
    for item in ordered:
        result = item["result"]
        if result == "DRAW":
            current_result, current_count = None, 0
            continue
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
        summary["expectancy"] = round(sum(pnl_values) / len(pnl_values), 8)
        summary["expectancy_status"] = "COMPUTED_FROM_RECORDED_NET_PNL_PER_VERIFIED_OUTCOME"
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
    if summary.get("expectancy") is None:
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
    summary["by_market_regime"] = _bucket(outcomes, "market_regime")
    summary["by_volatility_state"] = _bucket(outcomes, "volatility_state")
    summary["by_signal_score_band"] = _bucket(outcomes, "signal_score_band")
    summary["by_ml_status"] = _bucket(outcomes, "ml_status")
    summary["by_historical_evidence_status"] = _bucket(outcomes, "historical_evidence_status")
    summary["signal_score_note"] = (
        "The source bot's indicator confidence is a directional score, not a calibrated win probability."
    )
    summary["by_strategy"] = _bucket(outcomes, "strategy")
    summary["by_dhaka_time_bucket"] = _bucket(outcomes, "dhaka_hour_bucket")
    minimum_segment_sample = 5
    def leaders_for(segments: dict[str, dict[str, Any]]) -> dict[str, Any]:
        eligible = [
            (name, metrics) for name, metrics in segments.items()
            if metrics["decisive_trades"] >= minimum_segment_sample
        ]
        return {
            "minimum_decisive_sample": minimum_segment_sample,
            "best": max(eligible, key=lambda x: x[1]["win_rate_percent"])[0] if eligible else None,
            "worst": min(eligible, key=lambda x: x[1]["win_rate_percent"])[0] if eligible else None,
            "status": "DESCRIPTIVE_ONLY" if eligible else "INSUFFICIENT_SEGMENT_SAMPLE",
        }

    summary["asset_leaders"] = leaders_for(summary["by_asset"])
    summary["leader_comparison_note"] = (
        "Best/worst labels are descriptive rankings only. Compare Wilson 95% intervals and "
        "use larger independent samples before claiming a meaningful performance difference."
    )
    summary["market_condition_leaders"] = leaders_for(summary["by_market_condition"])
    summary["market_regime_leaders"] = leaders_for(summary["by_market_regime"])
    summary["strategy_leaders"] = leaders_for(summary["by_strategy"])
    summary["data_quality"] = {
        "verified_outcome_count": len(outcomes),
        "decisive_outcome_count": len(decisive),
        "outcomes_missing_symbol": sum(1 for x in outcomes if not x["symbol"]),
        "outcomes_missing_side": sum(1 for x in outcomes if not x["side"]),
        "outcomes_missing_timestamp": sum(1 for x in outcomes if not x["occurred_at"]),
        "outcomes_missing_market_condition": sum(1 for x in outcomes if not x["market_condition"]),
        "outcomes_missing_market_regime": sum(1 for x in outcomes if not x["market_regime"]),
        "outcomes_missing_volatility_state": sum(1 for x in outcomes if not x["volatility_state"]),
        "outcomes_missing_signal_score": sum(1 for x in outcomes if x["signal_score"] is None),
        "monetary_return_coverage": round(sum(1 for x in pnl_values if x is not None) / len(outcomes), 4) if outcomes else 0.0,
    }
    return summary
