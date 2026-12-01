"""Trace helpers to be called at each real calculation boundary in Trading-AII."""
from __future__ import annotations

import json
import logging
import math
import queue
import re
import sys
import threading
import time
from contextlib import contextmanager
from typing import Any, Iterator
from uuid import uuid4

from .config import settings
from .events import TraceEvent, new_trace_id

logger = logging.getLogger("trading_aii_guardian.trace")
logger.setLevel(logging.INFO)
if not logger.handlers:
    _handler = logging.StreamHandler(sys.stderr)
    _handler.setLevel(logging.INFO)
    logger.addHandler(_handler)
    logger.propagate = False

_AUDIT_QUEUE: queue.Queue = queue.Queue(maxsize=2000)
_AUDIT_WORKER_LOCK = threading.Lock()
_AUDIT_WORKER_STARTED = False


def _persist_worker() -> None:
    """Persist events in the background so database latency cannot block signals."""
    while True:
        payload = _AUDIT_QUEUE.get()
        try:
            from .audit_store import save_trace_event
            save_trace_event(payload)
        except Exception:
            logger.exception("Guardian audit database write failed; local event log retained")
        finally:
            _AUDIT_QUEUE.task_done()


def _ensure_audit_worker() -> None:
    global _AUDIT_WORKER_STARTED
    if _AUDIT_WORKER_STARTED:
        return
    with _AUDIT_WORKER_LOCK:
        if _AUDIT_WORKER_STARTED:
            return
        worker = threading.Thread(target=_persist_worker, name="guardian-audit-writer", daemon=True)
        worker.start()
        _AUDIT_WORKER_STARTED = True


_SECRET_KEY_PARTS = ("token", "api_key", "apikey", "password", "passwd",
                     "secret", "authorization", "database_url", "dsn",
                     "credential", "chat_id")
_QUERY_SECRET = re.compile(
    r"(?i)([?&](?:apikey|api_key|token|password|secret)=)[^&\s]+"
)
_TELEGRAM_TOKEN = re.compile(r"(?i)(bot)\d{6,}:[A-Za-z0-9_-]{20,}")


def _safe_value(value: Any, key: str = "") -> Any:
    """Convert values to JSON-safe data and redact credential-like fields."""
    normalized_key = key.lower().replace("-", "_")
    if any(part in normalized_key for part in _SECRET_KEY_PARTS):
        return "[REDACTED]"
    if isinstance(value, str):
        return _TELEGRAM_TOKEN.sub(r"\1[REDACTED]", _QUERY_SECRET.sub(r"\1[REDACTED]", value))
    if value is None or isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        if isinstance(value, float) and not math.isfinite(value):
            return None
        return value
    if isinstance(value, dict):
        return {str(k): _safe_value(v, str(k)) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_safe_value(v) for v in value]
    if hasattr(value, "item"):
        try:
            return _safe_value(value.item(), key)
        except Exception:
            pass
    if hasattr(value, "isoformat"):
        try:
            return value.isoformat()
        except Exception:
            pass
    return repr(value)[:500]


def emit_event(event: TraceEvent) -> dict[str, Any]:
    """Log locally and persist to Guardian DB; audit failure never changes bot logic."""
    payload = _safe_value(event.to_dict())
    encoded = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    original_bytes = len(encoded.encode("utf-8"))
    if original_bytes > settings.trace_payload_limit:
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
            _ensure_audit_worker()
            _AUDIT_QUEUE.put_nowait(payload)
        except queue.Full:
            logger.error("Guardian audit queue full; event %s remains in local log only",
                         payload.get("event_id"))
        except Exception:
            logger.exception("Guardian audit enqueue failed; event remains in local log")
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
            error=_safe_value(error), duration_ms=round((time.perf_counter() - started) * 1000, 3),
        ))


def trace_function(component: str):
    """Coarse entry/exit decorator; deliberately does not serialize function arguments."""
    def decorate(func):
        def wrapped(*args, **kwargs):
            trace_id = kwargs.pop("_guardian_trace_id", None) or new_trace_id()
            with trace_step(component=component, operation=func.__qualname__,
                            trace_id=trace_id):
                return func(*args, **kwargs)
        wrapped.__name__ = getattr(func, "__name__", "wrapped")
        wrapped.__doc__ = func.__doc__
        return wrapped
    return decorate
