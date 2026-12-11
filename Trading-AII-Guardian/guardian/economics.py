"""Payout-aware economics for explicitly labelled simulated/verified trades.

This module never guesses stake, payout, fees or slippage. Inputs must be
provided by the caller and outputs are estimates under those stated terms.
It does not connect to a broker or execute trades.
"""
from __future__ import annotations

from math import isfinite
from typing import Any, Iterable, Mapping


def _finite_positive(value: Any, name: str) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{name} must be a finite positive number") from exc
    if not isfinite(number) or number <= 0:
        raise ValueError(f"{name} must be a finite positive number")
    return number


def _finite_nonnegative(value: Any, name: str) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{name} must be finite and non-negative") from exc
    if not isfinite(number) or number < 0:
        raise ValueError(f"{name} must be finite and non-negative")
    return number


def calculate_trade_net_pnl(
    result: str,
    stake: float,
    payout_rate: float,
    *,
    fee: float = 0.0,
    slippage_bps: float = 0.0,
) -> dict[str, float | str]:
    """Estimate one binary-payout trade's net P&L using explicit cost inputs.

    payout_rate is profit earned on a WIN as a fraction of stake (e.g. 0.80).
    A LOSS loses the stake; DRAW returns stake with no gross P&L.
    fee is a fixed currency cost per trade. Slippage is approximated as
    stake * basis_points / 10_000 and is charged on every outcome.
    """
    outcome = str(result).upper()
    if outcome not in {"WIN", "LOSS", "DRAW"}:
        raise ValueError("result must be WIN, LOSS or DRAW")
    amount = _finite_positive(stake, "stake")
    payout = _finite_nonnegative(payout_rate, "payout_rate")
    charges = _finite_nonnegative(fee, "fee")
    slip_bps = _finite_nonnegative(slippage_bps, "slippage_bps")
    if slip_bps > 10_000:
        raise ValueError("slippage_bps cannot exceed 10,000")
    gross = amount * payout if outcome == "WIN" else (-amount if outcome == "LOSS" else 0.0)
    slippage_cost = amount * slip_bps / 10_000.0
    total_cost = charges + slippage_cost
    net = gross - total_cost
    if not all(isfinite(value) for value in (gross, slippage_cost, total_cost, net)):
        raise ValueError("trade economics overflowed the finite numeric range")
    return {
        "result": outcome,
        "stake": amount,
        "payout_rate": payout,
        "gross_pnl": gross,
        "fee": charges,
        "slippage_bps": slip_bps,
        "slippage_cost": slippage_cost,
        "total_cost": total_cost,
        "net_pnl": net,
        "return_on_stake_percent": net / amount * 100.0,
        "calculation_status": "ESTIMATED_FROM_EXPLICIT_TERMS",
    }


def summarize_trade_economics(
    trades: Iterable[Mapping[str, Any]],
    *,
    starting_equity: float,
) -> dict[str, Any]:
    """Summarize chronological trade P&L; all records require explicit terms."""
    initial = _finite_positive(starting_equity, "starting_equity")
    rows = list(trades)
    if not rows:
        raise ValueError("at least one trade is required")
    calculated = []
    for index, row in enumerate(rows):
        try:
            calculated.append(calculate_trade_net_pnl(
                row["result"], row["stake"], row["payout_rate"],
                fee=row.get("fee", 0.0),
                slippage_bps=row.get("slippage_bps", 0.0),
            ))
        except (KeyError, TypeError, ValueError) as exc:
            raise ValueError(f"invalid trade at index {index}: {exc}") from exc

    pnls = [float(item["net_pnl"]) for item in calculated]
    wins = sum(1 for item in calculated if item["result"] == "WIN")
    losses = sum(1 for item in calculated if item["result"] == "LOSS")
    draws = sum(1 for item in calculated if item["result"] == "DRAW")
    decisive = wins + losses
    positive = sum(value for value in pnls if value > 0)
    negative = abs(sum(value for value in pnls if value < 0))
    equity = initial
    peak = initial
    max_drawdown = 0.0
    max_drawdown_percent = 0.0
    curve = []
    for pnl in pnls:
        equity += pnl
        peak = max(peak, equity)
        drawdown = peak - equity
        drawdown_percent = drawdown / peak * 100.0 if peak > 0 else 0.0
        max_drawdown = max(max_drawdown, drawdown)
        max_drawdown_percent = max(max_drawdown_percent, drawdown_percent)
        curve.append(equity)

    total_pnl = sum(pnls)
    total_stake = sum(float(item["stake"]) for item in calculated)
    if not all(isfinite(value) for value in (equity, total_pnl, total_stake, max_drawdown, max_drawdown_percent)):
        raise ValueError("summary economics overflowed the finite numeric range")
    return {
        "trade_count": len(calculated),
        "wins": wins,
        "losses": losses,
        "draws": draws,
        "decisive_trades": decisive,
        "win_rate_percent": wins / decisive * 100.0 if decisive else None,
        "loss_rate_percent": losses / decisive * 100.0 if decisive else None,
        "total_stake": total_stake,
        "net_pnl": total_pnl,
        "expectancy_per_trade": total_pnl / len(calculated),
        "expectancy_percent_of_stake": total_pnl / total_stake * 100.0 if total_stake else None,
        "profit_factor": positive / negative if negative else (None if positive == 0 else "infinite"),
        "starting_equity": initial,
        "ending_equity": equity,
        "max_drawdown": max_drawdown,
        "max_drawdown_percent_of_peak_equity": max_drawdown_percent,
        "equity_curve": curve,
        "calculation_status": "ESTIMATED_FROM_EXPLICIT_PAYOUT_AND_COST_ASSUMPTIONS",
        "assumptions": {
            "win_gross_profit": "stake * payout_rate",
            "loss_gross_pnl": "-stake",
            "draw_gross_pnl": "0",
            "slippage_cost": "stake * slippage_bps / 10,000",
            "fees_and_slippage_apply_to_all_outcomes": True,
            "trade_order": "input order; caller must supply chronological order",
            "not_a_broker_statement": True,
        },
        "per_trade": calculated,
    }


def summarize_paper_observations(
    observations: Iterable[Mapping[str, Any]],
    terms_by_trace_id: Mapping[str, Mapping[str, Any]],
    *,
    starting_equity: float,
) -> dict[str, Any]:
    """Join verified paper outcomes to explicit per-trade economics assumptions.

    Observations with a result/price integrity mismatch are excluded. An
    observation without explicit stake and payout terms is counted as missing,
    never assigned defaults. The input may be unordered; timezone-aware
    occurred_at timestamps determine the equity-curve order.
    """
    from datetime import datetime

    rows = list(observations)
    seen: set[str] = set()
    eligible: list[tuple[datetime, dict[str, Any]]] = []
    missing_terms = 0
    integrity_excluded = 0
    for index, observation in enumerate(rows):
        trace_id = str(observation.get("trace_id") or "")
        if not trace_id:
            raise ValueError(f"paper observation at index {index} has no trace_id")
        if trace_id in seen:
            raise ValueError(f"duplicate paper observation trace_id: {trace_id}")
        seen.add(trace_id)
        if observation.get("result_integrity") != "MATCH":
            integrity_excluded += 1
            continue
        terms = terms_by_trace_id.get(trace_id)
        if not isinstance(terms, Mapping) or "stake" not in terms or "payout_rate" not in terms:
            missing_terms += 1
            continue
        timestamp = observation.get("occurred_at")
        try:
            occurred = timestamp if isinstance(timestamp, datetime) else datetime.fromisoformat(
                str(timestamp).replace("Z", "+00:00")
            )
        except (TypeError, ValueError) as exc:
            raise ValueError(f"invalid occurred_at for trace_id {trace_id}") from exc
        if occurred.tzinfo is None or occurred.utcoffset() is None:
            raise ValueError(f"occurred_at for trace_id {trace_id} must include a timezone")
        trade = {
            "result": observation.get("result"),
            "stake": terms["stake"],
            "payout_rate": terms["payout_rate"],
            "fee": terms.get("fee", 0.0),
            "slippage_bps": terms.get("slippage_bps", 0.0),
        }
        eligible.append((occurred, trade))

    eligible.sort(key=lambda item: item[0])
    if not eligible:
        return {
            "eligible_trade_count": 0,
            "missing_terms_count": missing_terms,
            "integrity_excluded_count": integrity_excluded,
            "economics": None,
            "status": "INSUFFICIENT_EXPLICIT_ECONOMIC_DATA",
            "note": "No integrity-matched paper observations have complete explicit stake and payout terms.",
        }
    summary = summarize_trade_economics(
        [trade for _, trade in eligible],
        starting_equity=starting_equity,
    )
    return {
        "eligible_trade_count": len(eligible),
        "missing_terms_count": missing_terms,
        "integrity_excluded_count": integrity_excluded,
        "economics": summary,
        "status": "ESTIMATED_FROM_EXPLICIT_TERMS",
        "note": "Chronological estimate from matched paper outcomes and caller-supplied terms; not a broker statement.",
    }
