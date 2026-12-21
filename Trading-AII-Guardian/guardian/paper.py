"""Read-only paper outcome ledger built from committed source-bot observations.

This is not an order simulator or an alternative-strategy backtest. It records
only decisions that later have a committed, trace-correlated source outcome.
No broker/API order is ever sent and no source database is written.
"""
from __future__ import annotations

import math
from datetime import datetime
from uuid import UUID
from typing import Any

from .audit_store import _connect


def _section(event: dict[str, Any], name: str) -> dict[str, Any]:
    value = event.get(name)
    return value if isinstance(value, dict) else {}


def _finite_positive(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) and number > 0 else None


def build_paper_observation(
    decision_event: dict[str, Any], outcome_event: dict[str, Any]
) -> dict[str, Any] | None:
    """Build a virtual outcome only for a committed, correlated source trade."""
    trace_id = str(decision_event.get("trace_id") or "")
    if trace_id != str(outcome_event.get("trace_id") or ""):
        return None
    try:
        trace_id = str(UUID(trace_id))
    except (ValueError, TypeError, AttributeError):
        return None
    if decision_event.get("component") != "decision.final":
        return None
    if outcome_event.get("component") != "outcome.verification":
        return None

    decision = _section(decision_event, "decision")
    outputs = _section(decision_event, "outputs")
    final_decision = decision.get("final_decision") or outputs.get("decision")
    if final_decision not in {"BUY", "SELL"}:
        return None

    inputs = _section(outcome_event, "inputs")
    result_outputs = _section(outcome_event, "outputs")
    quality = _section(outcome_event, "data_quality")
    if quality.get("source_trade_commit_succeeded") is not True:
        return None
    result = str(result_outputs.get("result") or "").upper()
    if result not in {"WIN", "LOSS", "DRAW"}:
        return None
    side = str(inputs.get("side") or "").upper()
    if side != final_decision:
        return None
    entry = _finite_positive(inputs.get("entry_price"))
    exit_price = _finite_positive(inputs.get("exit_price"))
    if entry is None or exit_price is None:
        return None

    expected = (
        "WIN" if exit_price > entry else "LOSS" if exit_price < entry else "DRAW"
    ) if side == "BUY" else (
        "WIN" if exit_price < entry else "LOSS" if exit_price > entry else "DRAW"
    )
    integrity = "MATCH" if expected == result else "RESULT_PRICE_MISMATCH"
    gross_return = (
        (exit_price - entry) / entry * 100.0
        if side == "BUY" else (entry - exit_price) / entry * 100.0
    )
    if not math.isfinite(gross_return):
        return None
    occurred = outcome_event.get("occurred_at")
    if isinstance(occurred, datetime):
        occurred_at = occurred
    elif isinstance(occurred, str):
        try:
            occurred_at = datetime.fromisoformat(occurred.replace("Z", "+00:00"))
        except ValueError:
            return None
    else:
        return None
    if occurred_at.tzinfo is None or occurred_at.utcoffset() is None:
        return None
    symbol = str(outcome_event.get("symbol") or decision_event.get("symbol") or "").strip()
    timeframe = str(inputs.get("timeframe") or outcome_event.get("timeframe") or "").strip()
    if not symbol or not timeframe:
        return None
    final = outputs.get("final") if isinstance(outputs.get("final"), dict) else {}
    confidence = final.get("combined_confidence")
    try:
        confidence = float(confidence) if confidence is not None else None
        if confidence is not None and not math.isfinite(confidence):
            confidence = None
    except (TypeError, ValueError):
        confidence = None
    return {
        "trace_id": trace_id,
        "symbol": str(symbol or "")[:32],
        "side": side,
        "timeframe": str(timeframe or "")[:16],
        "decision": final_decision,
        "result": result,
        "entry_price": entry,
        "exit_price": exit_price,
        "gross_return_percent": round(gross_return, 8),
        "result_integrity": integrity,
        "occurred_at": occurred_at.isoformat(),
        "combined_confidence": confidence,
        "source": "committed_source_outcome_twelve_data",
    }


def sync_paper_ledger(events: list[dict[str, Any]]) -> dict[str, int]:
    """Pair decision and committed outcomes in one idempotent DB transaction.

    Invalid/incomplete pairs are skipped before opening a database connection.
    A database error aborts the batch so the worker can retry it safely.
    """
    decisions: dict[str, dict[str, Any]] = {}
    outcomes: dict[str, dict[str, Any]] = {}
    for event in events:
        if not isinstance(event, dict):
            continue
        trace_id = str(event.get("trace_id") or "")
        if not trace_id:
            continue
        if event.get("component") == "decision.final":
            decisions[trace_id] = event
        elif event.get("component") == "outcome.verification":
            outcomes[trace_id] = event

    observations = []
    skipped = 0
    for trace_id, outcome in outcomes.items():
        decision = decisions.get(trace_id)
        observation = build_paper_observation(decision, outcome) if decision else None
        if observation is None:
            skipped += 1
        else:
            observations.append(observation)

    inserted = mismatches = 0
    if observations:
        with _connect() as conn:
            for observation in observations:
                row = conn.execute(
                    """INSERT INTO guardian_paper_observations
                       (trace_id, symbol, side, timeframe, decision, result,
                        entry_price, exit_price, gross_return_percent,
                        result_integrity, occurred_at, combined_confidence, source)
                       VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
                       ON CONFLICT (trace_id) DO NOTHING
                       RETURNING trace_id""",
                    (
                        observation["trace_id"], observation["symbol"], observation["side"],
                        observation["timeframe"], observation["decision"], observation["result"],
                        observation["entry_price"], observation["exit_price"],
                        observation["gross_return_percent"], observation["result_integrity"],
                        datetime.fromisoformat(observation["occurred_at"]),
                        observation["combined_confidence"], observation["source"],
                    ),
                ).fetchone()
                if row:
                    inserted += 1
                    if observation["result_integrity"] != "MATCH":
                        mismatches += 1
    return {"inserted": inserted, "mismatches": mismatches, "skipped": skipped}


def paper_summary(days: int = 30) -> dict[str, Any]:
    if not 1 <= days <= 365:
        raise ValueError("days must be between 1 and 365")
    with _connect() as conn:
        # Keep headline metrics and segment breakdown on one consistent,
        # read-only snapshot while new observations may be arriving.
        conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        row = conn.execute(
            """SELECT COUNT(*),
                      COUNT(*) FILTER (WHERE result_integrity='MATCH'),
                      COUNT(*) FILTER (WHERE result='WIN' AND result_integrity='MATCH'),
                      COUNT(*) FILTER (WHERE result='LOSS' AND result_integrity='MATCH'),
                      COUNT(*) FILTER (WHERE result='DRAW' AND result_integrity='MATCH'),
                      AVG(gross_return_percent) FILTER (WHERE result_integrity='MATCH'),
                      COUNT(*) FILTER (WHERE result_integrity<>'MATCH')
               FROM guardian_paper_observations
               WHERE occurred_at >= NOW() - (%s * INTERVAL '1 day')""",
            (days,),
        ).fetchone()
        total, matched_total, wins, losses, draws, avg_return, mismatches = row
        segment_rows = conn.execute(
            """SELECT symbol, timeframe, COUNT(*),
                      COUNT(*) FILTER (WHERE result='WIN'),
                      COUNT(*) FILTER (WHERE result='LOSS'),
                      COUNT(*) FILTER (WHERE result='DRAW'),
                      AVG(gross_return_percent)
               FROM guardian_paper_observations
               WHERE occurred_at >= NOW() - (%s * INTERVAL '1 day')
                 AND result_integrity='MATCH'
               GROUP BY symbol, timeframe
               ORDER BY COUNT(*) DESC, symbol ASC, timeframe ASC
               LIMIT 10""",
            (days,),
        ).fetchall()
    breakdown = []
    for symbol, timeframe, count, segment_wins, segment_losses, segment_draws, segment_avg in segment_rows:
        segment_decisive = segment_wins + segment_losses
        breakdown.append({
            "symbol": symbol, "timeframe": timeframe, "matched_total": count,
            "wins": segment_wins, "losses": segment_losses, "draws": segment_draws,
            "win_rate_percent": round(segment_wins / segment_decisive * 100, 2)
                if segment_decisive else None,
            "average_gross_return_percent": round(float(segment_avg), 6)
                if segment_avg is not None else None,
        })
    decisive = wins + losses
    return {
        "days": days, "total": total, "matched_total": matched_total,
        "wins": wins, "losses": losses,
        "draws": draws, "breakdown": breakdown,
        "win_rate_percent": round(wins / decisive * 100, 2) if decisive else None,
        "average_gross_return_percent": round(float(avg_return), 6) if avg_return is not None else None,
        "result_price_mismatches": mismatches,
        "limitations": [
            "Read-only virtual ledger; no broker orders or capital are used.",
            "Gross price movement excludes spread, fees, slippage, latency and platform settlement rules.",
            "Outcome uses the source bot's Twelve Data expiry-open comparison and may differ from broker/platform results.",
            "Only trace-correlated source trades with committed outcomes are included; this is not an independent strategy backtest.",
        ],
    }
