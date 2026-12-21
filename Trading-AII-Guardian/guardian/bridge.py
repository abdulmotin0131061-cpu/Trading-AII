"""Small, dependency-light adapter for instrumenting the live signal bot.

Import this module from the source bot only after adding the Guardian package
directory to PYTHONPATH. Calls are observational: they return no trading
recommendation and must never be used to alter the source calculation.
"""
from __future__ import annotations

import hashlib
import json
import logging
import time
from typing import Any
from uuid import uuid4

from .events import TraceEvent, new_trace_id
from .trace import emit_event, _safe_value, trace_function, _ACTIVE_TRACE_ID, _ACTIVE_SYMBOL, _ACTIVE_TIMEFRAME

logger = logging.getLogger("trading_aii_guardian.bridge")


def new_signal_trace_id() -> str:
    """Create one correlation ID per symbol/analysis cycle."""
    return new_trace_id()


def get_active_trace_id() -> str | None:
    """Return the current nested calculation's correlation ID, if any."""
    return _ACTIVE_TRACE_ID.get()


def get_active_symbol() -> str | None:
    return _ACTIVE_SYMBOL.get()


def get_active_timeframe() -> str | None:
    return _ACTIVE_TIMEFRAME.get()


def data_fingerprint(data: Any) -> dict[str, Any]:
    """Describe a large input without silently dropping it from the audit."""
    try:
        if hasattr(data, "tobytes") and hasattr(data, "shape") and hasattr(data, "dtype"):
            raw = data.tobytes()
            return {"sha256": hashlib.sha256(raw).hexdigest(),
                    "shape": list(data.shape), "dtype": str(data.dtype),
                    "element_count": int(data.size), "byte_count": len(raw),
                    "trace_completeness": "HASH_ONLY"}
        if hasattr(data, "to_json"):
            raw = data.to_json(orient="split", date_format="iso").encode("utf-8")
            rows = int(len(data))
        else:
            raw = json.dumps(_safe_value(data), sort_keys=True, default=str).encode("utf-8")
            rows = len(data) if hasattr(data, "__len__") else 1
        return {"sha256": hashlib.sha256(raw).hexdigest(), "row_count": rows,
                "byte_count": len(raw), "storage_ref": None,
                "trace_completeness": "HASH_ONLY"}
    except Exception as exc:
        return {"trace_completeness": "INCOMPLETE",
                "fingerprint_error": type(exc).__name__}


def record_stage(
    *,
    trace_id: str,
    component: str,
    operation: str,
    symbol: str | None = None,
    timeframe: str = "1min",
    code_version: str | None = None,
    inputs: dict[str, Any] | None = None,
    parameters: dict[str, Any] | None = None,
    intermediates: dict[str, Any] | None = None,
    outputs: dict[str, Any] | None = None,
    decision: dict[str, Any] | None = None,
    data_quality: dict[str, Any] | None = None,
    status: str = "ok",
    duration_ms: float | None = None,
    parent_event_id: str | None = None,
) -> str:
    """Emit one explicit calculation-stage event and return its event ID."""
    event_id = str(uuid4())
    try:
        event = TraceEvent(
            event_type="calculation", component=component, operation=operation,
            trace_id=trace_id, event_id=event_id, parent_event_id=parent_event_id,
            symbol=symbol, timeframe=timeframe, code_version=code_version,
            inputs=_safe_value(inputs or {}), parameters=_safe_value(parameters or {}),
            intermediates=_safe_value(intermediates or {}),
            outputs=_safe_value(outputs or {}), decision=_safe_value(decision or {}),
            data_quality=_safe_value(data_quality or {}), status=status,
            duration_ms=duration_ms,
        )
        emit_event(event)
    except Exception:
        # Guardian must never interrupt or change the source bot's calculation.
        logger.exception("Guardian bridge failed while recording %s", component)
    return event_id


def timed_stage(*, trace_id: str, component: str, operation: str,
                symbol: str | None = None, timeframe: str = "1min"):
    """Context helper for a stage whose caller fills a mutable evidence dict."""
    from contextlib import contextmanager

    @contextmanager
    def _stage():
        started = time.perf_counter()
        evidence: dict[str, Any] = {
            "inputs": {}, "parameters": {}, "intermediates": {},
            "outputs": {}, "decision": {}, "data_quality": {},
        }
        status = "ok"
        try:
            yield evidence
        except Exception:
            status = "error"
            raise
        finally:
            record_stage(
                trace_id=trace_id, component=component, operation=operation,
                symbol=symbol, timeframe=timeframe,
                inputs=evidence["inputs"], parameters=evidence["parameters"],
                intermediates=evidence["intermediates"], outputs=evidence["outputs"],
                decision=evidence["decision"], data_quality=evidence["data_quality"],
                status=status, duration_ms=round((time.perf_counter()-started)*1000, 3),
            )
    return _stage()
