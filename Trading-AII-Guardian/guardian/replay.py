"""Deterministic, point-in-time candle replay primitives.

This module deliberately does not import main.py, load credentials, connect to
the source bot database, call market-data APIs, or execute proposal source code.
A reviewed pure evaluator is injected by the caller. Production-grade execution
of untrusted candidate code requires a separate OS/container sandbox.
"""
from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
import math
from types import MappingProxyType
from typing import Any, Callable, Mapping, Sequence

VALID_DECISIONS = {"BUY", "SELL", "NO_TRADE"}
REQUIRED_OHLCV = ("open", "high", "low", "close", "volume")


def _timestamp(value: Any) -> datetime:
    if isinstance(value, datetime):
        parsed = value
    elif isinstance(value, str):
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    else:
        raise ValueError("candle timestamp must be an ISO string or datetime")
    if parsed.tzinfo is None:
        raise ValueError("candle timestamp must include a timezone")
    return parsed.astimezone(timezone.utc)


def _finite_number(value: Any, field: str) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        raise ValueError(f"candle {field} must be numeric") from None
    if not math.isfinite(number):
        raise ValueError(f"candle {field} must be finite")
    return number


def normalize_candles(candles: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Validate and canonicalize OHLCV candles in strict chronological order."""
    if not candles:
        raise ValueError("at least one candle is required")
    normalized: list[dict[str, Any]] = []
    previous: datetime | None = None
    for index, raw in enumerate(candles):
        if not isinstance(raw, Mapping):
            raise ValueError(f"candle {index} must be a mapping")
        timestamp = _timestamp(raw.get("timestamp"))
        if previous is not None and timestamp <= previous:
            raise ValueError("candle timestamps must be unique and increasing")
        row: dict[str, Any] = {"timestamp": timestamp.isoformat()}
        values = {field: _finite_number(raw.get(field), field) for field in REQUIRED_OHLCV}
        if values["low"] > min(values["open"], values["close"], values["high"]):
            raise ValueError("candle low is inconsistent with OHLC")
        if values["high"] < max(values["open"], values["close"], values["low"]):
            raise ValueError("candle high is inconsistent with OHLC")
        if values["volume"] < 0:
            raise ValueError("candle volume cannot be negative")
        row.update(values)
        normalized.append(row)
        previous = timestamp
    return normalized


def candle_fingerprint(candles: Sequence[Mapping[str, Any]]) -> str:
    normalized = normalize_candles(candles)
    payload = json.dumps(normalized, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _freeze(value: Any) -> Any:
    if isinstance(value, dict):
        return MappingProxyType({key: _freeze(item) for key, item in value.items()})
    if isinstance(value, list):
        return tuple(_freeze(item) for item in value)
    return value


def _validate_decision(value: Any, evaluator_name: str) -> str:
    decision = str(value).upper()
    if decision not in VALID_DECISIONS:
        raise ValueError(f"{evaluator_name} returned an invalid decision")
    return decision


def replay_paired_decisions(
    candles: Sequence[Mapping[str, Any]],
    *,
    baseline_evaluator: Callable[[tuple, Mapping[str, Any]], str],
    candidate_evaluator: Callable[[tuple, Mapping[str, Any]], str],
    baseline_version: str,
    candidate_version: str,
    proposal_id: str,
    approval_status: str,
    symbol: str,
    timeframe: str,
    warmup_candles: int = 50,
    max_cases: int = 5000,
) -> dict[str, Any]:
    """Run two reviewed pure evaluators over identical closed-candle prefixes.

    At index i, each evaluator sees candles[:i] only; candle i is reserved as
    the next observed candle and is never passed into either decision function.
    This prevents direct current/future-candle leakage at the adapter boundary.
    """
    if approval_status != "approved_for_testing":
        raise PermissionError("proposal must be approved_for_testing")
    if not proposal_id or not symbol or not timeframe:
        raise ValueError("proposal_id, symbol and timeframe are required")
    if not baseline_version or not candidate_version:
        raise ValueError("both evaluator versions must be pinned")
    if warmup_candles < 1 or max_cases < 1:
        raise ValueError("warmup_candles and max_cases must be positive")

    rows = normalize_candles(candles)
    if len(rows) <= warmup_candles:
        raise ValueError("insufficient candles after warmup")
    if len(rows) - warmup_candles > max_cases:
        raise ValueError("replay exceeds max_cases; use an explicit bounded dataset")

    frozen_rows = tuple(_freeze(dict(row)) for row in rows)
    paired: list[dict[str, Any]] = []
    for index in range(warmup_candles, len(frozen_rows)):
        history = frozen_rows[:index]
        next_candle = frozen_rows[index]
        # The context contains only the timestamp of the next candle, not OHLCV.
        context = MappingProxyType({
            "symbol": symbol,
            "timeframe": timeframe,
            "decision_at": history[-1]["timestamp"],
            "next_candle_timestamp": next_candle["timestamp"],
            "history_count": len(history),
        })
        baseline = _validate_decision(
            baseline_evaluator(history, context), "baseline evaluator"
        )
        candidate = _validate_decision(
            candidate_evaluator(history, context), "candidate evaluator"
        )
        paired.append({
            "case_id": f"{symbol}:{timeframe}:{history[-1]['timestamp']}",
            "baseline_decision": baseline,
            "candidate_decision": candidate,
            "decision_at": history[-1]["timestamp"],
            "next_candle_timestamp": next_candle["timestamp"],
        })

    normalized_json = json.dumps(rows, sort_keys=True, separators=(",", ":"))
    dataset_hash = hashlib.sha256(normalized_json.encode("utf-8")).hexdigest()
    result_payload = json.dumps(paired, sort_keys=True, separators=(",", ":"))
    return {
        "status": "COMPLETED",
        "replay_type": "POINT_IN_TIME_PAIRED_CANDLE_REPLAY",
        "proposal_id": proposal_id,
        "symbol": symbol,
        "timeframe": timeframe,
        "baseline_version": baseline_version,
        "candidate_version": candidate_version,
        "dataset_fingerprint": dataset_hash,
        "baseline_candle_count": len(rows),
        "warmup_candle_count": warmup_candles,
        "paired_case_count": len(paired),
        "paired_decision_fingerprint": hashlib.sha256(
            result_payload.encode("utf-8")
        ).hexdigest(),
        "cases": paired,
        "safety": {
            "approval_checked": True,
            "same_point_in_time_history_for_both": True,
            "current_and_future_ohlcv_hidden_from_evaluators": True,
            "source_bot_imported": False,
            "source_database_written": False,
            "market_api_called": False,
            "broker_order_sent": False,
            "proposal_source_executed": False,
        },
        "limitations": [
            "Evaluator callables must be reviewed, deterministic and side-effect free.",
            "This adapter does not recreate the source bot's complete strategy automatically.",
            "Next-candle timestamps are exposed for alignment; next-candle OHLCV is hidden.",
            "Outcome labels and net P&L must be joined in a separate leakage-safe evaluator.",
            "This in-process interface is not an OS-level security sandbox for untrusted code.",
        ],
    }
