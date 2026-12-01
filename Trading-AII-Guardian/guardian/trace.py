"""Trace helpers to be called at each real calculation boundary in Trading-AII."""
from __future__ import annotations

import json
import logging
import time
from contextlib import contextmanager
from typing import Any, Iterator
from uuid import uuid4

from .config import settings
from .events import TraceEvent, new_trace_id

logger = logging.getLogger("trading_aii_guardian.trace")


def _safe_value(value: Any) -> Any:
    """Convert common Python/numpy-like values to JSON-safe representations."""
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    if isinstance(value, dict):
        return {str(k): _safe_value(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_safe_value(v) for v in value]
    if hasattr(value, "item"):
        try:
            return _safe_value(value.item())
        except Exception:
            pass
    if hasattr(value, "isoformat"):
        try:
            return value.isoformat()
        except Exception:
            pass
    return repr(value)


def emit_event(event: TraceEvent) -> dict[str, Any]:
    """Log every event locally and persist it when Guardian DB is configured.

    Database failure never changes the source bot's calculation result. The
    local structured log remains available for later recovery/inspection.
    """
    payload = _safe_value(event.to_dict())
    encoded = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    original_bytes = len(encoded.encode("utf-8"))
    if original_bytes > settings.trace_payload_limit:
        # Do not silently pretend a truncated calculation is complete.
        payload["metadata"] = {
            **payload.get("metadata", {}),
            "payload_truncated": True,
            "original_bytes": original_bytes,
            "trace_completeness": "INCOMPLETE",
        }
        payload["inputs"] = {"omitted": "payload limit exceeded; attach immutable data reference"}
        payload["intermediates"] = {"omitted": "payload limit exceeded; attach immutable data reference"}
        payload["outputs"] = {"omitted": "payload limit exceeded; attach immutable data reference"}
        encoded = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    logger.info("GUARDIAN_TRACE %s", encoded)
    if settings.audit_database_url:
        try:
            from .audit_store import save_trace_event
            save_trace_event(payload)
        except Exception:
            logger.exception("Guardian audit database write failed; event remains in local log")
    return payload


@contextmanager
def trace_step(
    *,
    component: str,
    operation: str,
    trace_id: str | None = None,
    parent_event_id: str | None = None,
    symbol: str | None = None,
    timeframe: str | None = None,
    code_version: str | None = None,
    inputs: dict[str, Any] | None = None,
    parameters: dict[str, Any] | None = None,
) -> Iterator[dict[str, Any]]:
    """Wrap one calculation and record its actual intermediate/output values."""
    started = time.perf_counter()
    event_id = str(uuid4())
    ctx: dict[str, Any] = {"intermediates": {}, "outputs": {}, "decision": {}, "data_quality": {}}
    status = "ok"
    error: dict[str, Any] = {}
    try:
        yield ctx
    except Exception as exc:
        status = "error"
        error = {"type": type(exc).__name__, "message": str(exc)[:1000]}
        raise
    finally:
        emit_event(TraceEvent(
            event_type="calculation", component=component, operation=operation,
            trace_id=trace_id or new_trace_id(), event_id=event_id,
            parent_event_id=parent_event_id, symbol=symbol, timeframe=timeframe,
            code_version=code_version, inputs=_safe_value(inputs or {}),
            parameters=_safe_value(parameters or {}),
            intermediates=_safe_value(ctx["intermediates"]),
            outputs=_safe_value(ctx["outputs"]), decision=_safe_value(ctx["decision"]),
            data_quality=_safe_value(ctx["data_quality"]), status=status,
            error=error, duration_ms=round((time.perf_counter() - started) * 1000, 3),
        ))


def trace_function(component: str):
    """Coarse entry/exit decorator; use trace_step inside calculations for detail."""
    def decorate(func):
        def wrapped(*args, **kwargs):
            trace_id = kwargs.pop("_guardian_trace_id", None) or new_trace_id()
            with trace_step(component=component, operation=func.__qualname__, trace_id=trace_id,
                            inputs={"args_repr": repr(args)[:2000], "kwargs": repr(kwargs)[:2000]}):
                return func(*args, **kwargs)
        wrapped.__name__ = getattr(func, "__name__", "wrapped")
        wrapped.__doc__ = func.__doc__
        return wrapped
    return decorate
