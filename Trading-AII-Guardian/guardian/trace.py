"""Trace helpers to be called at each real calculation boundary in Trading-AII."""
from __future__ import annotations

import contextvars
import functools
import hashlib
import inspect
import json
import logging
import math
import queue
import re
import sys
import threading
import time
from contextlib import contextmanager
from datetime import datetime, timezone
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
_AUDIT_WORKER_THREAD: threading.Thread | None = None
_WRITER_STATS_LOCK = threading.Lock()
_WRITER_STATS = {
    "persisted_events": 0, "persistence_failures": 0, "dropped_events": 0,
    "persistence_retry_attempts": 0,
    "last_success_at": None, "last_error_at": None,
}


def _persist_event_with_retry(payload: dict[str, Any], *, attempts: int = 3) -> bool:
    """Retry transient Guardian DB failures off the trading thread."""
    if not 1 <= attempts <= 5:
        raise ValueError("attempts must be between 1 and 5")
    from .audit_store import save_trace_event
    for attempt in range(attempts):
        try:
            save_trace_event(payload)
            return True
        except Exception:
            if attempt + 1 >= attempts:
                logger.exception("Guardian audit write failed after %s attempts; local event log retained",
                                 attempts)
                return False
            with _WRITER_STATS_LOCK:
                _WRITER_STATS["persistence_retry_attempts"] += 1
            time.sleep(min(0.5 * (2 ** attempt), 2.0))
    return False


def _persist_worker() -> None:
    """Persist events in the background with bounded transient retries."""
    while True:
        payload = _AUDIT_QUEUE.get()
        try:
            if _persist_event_with_retry(payload):
                with _WRITER_STATS_LOCK:
                    _WRITER_STATS["persisted_events"] += 1
                    _WRITER_STATS["last_success_at"] = datetime.now(timezone.utc).isoformat()
            else:
                with _WRITER_STATS_LOCK:
                    _WRITER_STATS["persistence_failures"] += 1
                    _WRITER_STATS["last_error_at"] = datetime.now(timezone.utc).isoformat()
        except Exception:
            with _WRITER_STATS_LOCK:
                _WRITER_STATS["persistence_failures"] += 1
                _WRITER_STATS["last_error_at"] = datetime.now(timezone.utc).isoformat()
            logger.exception("Guardian audit writer failed unexpectedly; local event log retained")
        finally:
            _AUDIT_QUEUE.task_done()


def _ensure_audit_worker() -> None:
    global _AUDIT_WORKER_STARTED, _AUDIT_WORKER_THREAD
    if _AUDIT_WORKER_STARTED:
        return
    with _AUDIT_WORKER_LOCK:
        if _AUDIT_WORKER_STARTED:
            return
        worker = threading.Thread(target=_persist_worker, name="guardian-audit-writer", daemon=True)
        worker.start()
        _AUDIT_WORKER_THREAD = worker
        _AUDIT_WORKER_STARTED = True


_SECRET_KEY_PARTS = (
    "token", "api_key", "apikey", "password", "passwd", "secret",
    "authorization", "database_url", "dsn", "credential", "chat_id",
    "access_token", "client_secret", "private_key", "signing_key",
    "cookie", "session_id",
)
_QUERY_SECRET = re.compile(
    r"(?i)([?&](?:x-api-key|apikey|api_key|access_token|refresh_token|"
    r"client_secret|token|password|passwd|secret|signature|sig|auth)=)[^&\s]+"
)
_TELEGRAM_TOKEN = re.compile(r"(?i)(bot)\d{6,}:[A-Za-z0-9_-]{20,}")
_URL_CREDENTIALS = re.compile(r"(?i)([a-z][a-z0-9+.-]*://[^:/@\s]+:)[^@/\s]+(@)")
_BEARER_TOKEN = re.compile(r"(?i)(bearer\s+)[A-Za-z0-9._~+/-]+=*")
_BASIC_AUTH = re.compile(r"(?i)(basic\s+)[A-Za-z0-9+/]{8,}={0,2}")
_HEADER_SECRET = re.compile(
    r"(?i)((?:x-api-key|api-key|authorization|cookie|set-cookie)\s*[:=]\s*)[^\s,;]+"
)


def _safe_value(value: Any, key: str = "") -> Any:
    """Convert values to JSON-safe data and redact credential-like fields."""
    normalized_key = key.lower().replace("-", "_")
    if any(part in normalized_key for part in _SECRET_KEY_PARTS):
        return "[REDACTED]"
    if isinstance(value, str):
        value = _TELEGRAM_TOKEN.sub(r"\1[REDACTED]", value)
        value = _QUERY_SECRET.sub(r"\1[REDACTED]", value)
        value = _URL_CREDENTIALS.sub(r"\1[REDACTED]\2", value)
        value = _BEARER_TOKEN.sub(r"\1[REDACTED]", value)
        value = _BASIC_AUTH.sub(r"\1[REDACTED]", value)
        return _HEADER_SECRET.sub(r"\1[REDACTED]", value)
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
    # Never serialize arbitrary object repr(): custom repr methods can embed
    # credentials, payloads or unbounded private state.
    return f"[UNSERIALIZABLE:{type(value).__name__}]"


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
            with _WRITER_STATS_LOCK:
                _WRITER_STATS["dropped_events"] += 1
                _WRITER_STATS["last_error_at"] = datetime.now(timezone.utc).isoformat()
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


_ACTIVE_TRACE_ID: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "guardian_active_trace_id", default=None
)
_ACTIVE_SYMBOL: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "guardian_active_symbol", default=None
)
_ACTIVE_TIMEFRAME: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "guardian_active_timeframe", default=None
)


def _trace_summary(value: Any, key: str = "", depth: int = 0) -> Any:
    """Bound trace payload size while retaining shape, count and fingerprints."""
    if depth > 5:
        return {"type": type(value).__name__, "trace_completeness": "HASH_ONLY"}
    if hasattr(value, "to_json") and hasattr(value, "columns"):
        try:
            raw = value.to_json(orient="split", date_format="iso").encode("utf-8")
            return {
                "type": type(value).__name__,
                "row_count": int(len(value)),
                "columns": [str(x) for x in value.columns],
                "sha256": hashlib.sha256(raw).hexdigest(),
                "trace_completeness": "HASH_ONLY",
            }
        except Exception:
            return {"type": type(value).__name__, "trace_completeness": "INCOMPLETE"}
    if hasattr(value, "tobytes") and hasattr(value, "shape") and hasattr(value, "dtype"):
        try:
            raw = value.tobytes()
            return {
                "type": type(value).__name__,
                "shape": list(value.shape),
                "dtype": str(value.dtype),
                "sha256": hashlib.sha256(raw).hexdigest(),
                "element_count": int(value.size),
                "trace_completeness": "HASH_ONLY",
            }
        except Exception:
            return {"type": type(value).__name__, "trace_completeness": "INCOMPLETE"}
    if isinstance(value, dict):
        if len(value) > 100:
            raw = json.dumps(_safe_value(value), sort_keys=True, default=str).encode("utf-8")
            return {"key_count": len(value), "sha256": hashlib.sha256(raw).hexdigest(),
                    "trace_completeness": "HASH_ONLY"}
        return {str(k): _trace_summary(v, str(k), depth + 1) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        if len(value) > 100:
            raw = json.dumps(_safe_value(value), sort_keys=True, default=str).encode("utf-8")
            return {"item_count": len(value), "sha256": hashlib.sha256(raw).hexdigest(),
                    "trace_completeness": "HASH_ONLY"}
        return [_trace_summary(v, key, depth + 1) for v in value]
    return _safe_value(value, key)


def trace_function(component: str):
    """Record bounded function inputs/outputs without changing the return value.

    This is a function-boundary trace, not a claim that internal formula steps
    have been captured. A shared context ID correlates nested decorated calls.
    """
    def decorate(func):
        signature = inspect.signature(func)

        @functools.wraps(func)
        def wrapped(*args, **kwargs):
            explicit_trace_id = kwargs.pop("_guardian_trace_id", None)
            explicit_symbol = kwargs.pop("_guardian_symbol", None)
            explicit_timeframe = kwargs.pop("_guardian_timeframe", None)
            try:
                bound = signature.bind_partial(*args, **kwargs)
                explicit_trace_id = explicit_trace_id or bound.arguments.get("trace_id")
                inputs = {name: _trace_summary(value, name) for name, value in bound.arguments.items()}
            except Exception:
                bound = None
                inputs = {"argument_count": len(args), "keyword_names": sorted(kwargs)}
            trace_id = explicit_trace_id or _ACTIVE_TRACE_ID.get() or new_trace_id()
            if bound is not None and "trace_id" in signature.parameters and bound.arguments.get("trace_id") is None:
                bound.arguments["trace_id"] = trace_id
                call_args, call_kwargs = bound.args, bound.kwargs
            else:
                call_args, call_kwargs = args, kwargs
            symbol = explicit_symbol or (bound.arguments.get("symbol") if bound else None) or _ACTIVE_SYMBOL.get()
            timeframe = explicit_timeframe or (bound.arguments.get("timeframe") if bound else None) or _ACTIVE_TIMEFRAME.get()
            token = _ACTIVE_TRACE_ID.set(trace_id)
            symbol_token = _ACTIVE_SYMBOL.set(symbol)
            timeframe_token = _ACTIVE_TIMEFRAME.set(timeframe)
            try:
                with trace_step(
                    component=component, operation=func.__qualname__,
                    trace_id=trace_id, symbol=symbol, timeframe=timeframe,
                    inputs=inputs,
                ) as ctx:
                    result = func(*call_args, **call_kwargs)
                    ctx["outputs"] = {"return": _trace_summary(result, "return")}
                    ctx["data_quality"] = {
                        "trace_completeness": "BOUNDARY_ONLY",
                        "intermediate_formula_values_captured": False,
                    }
                    return result
            finally:
                _ACTIVE_TIMEFRAME.reset(timeframe_token)
                _ACTIVE_SYMBOL.reset(symbol_token)
                _ACTIVE_TRACE_ID.reset(token)
        return wrapped
    return decorate



def get_trace_writer_health() -> dict[str, Any]:
    """Expose queue and persistence status to Guardian's own health monitor."""
    with _WRITER_STATS_LOCK:
        stats = dict(_WRITER_STATS)
    thread_alive = bool(_AUDIT_WORKER_THREAD and _AUDIT_WORKER_THREAD.is_alive())
    queue_size = _AUDIT_QUEUE.qsize()
    queue_capacity = _AUDIT_QUEUE.maxsize
    last_error = stats.get("last_error_at")
    last_success = stats.get("last_success_at")
    unresolved_error = bool(last_error and (not last_success or last_error > last_success))
    if not settings.audit_database_url:
        status = "not_configured"
    elif not _AUDIT_WORKER_STARTED:
        status = "idle"
    elif not thread_alive:
        status = "error"
    elif queue_size >= int(queue_capacity * 0.8) or unresolved_error or stats.get("dropped_events", 0) > 0:
        status = "warning"
    else:
        status = "ok"
    return {
        "status": status, "worker_started": _AUDIT_WORKER_STARTED,
        "worker_alive": thread_alive, "queue_size": queue_size,
        "queue_capacity": queue_capacity,
        "queue_utilization_percent": round(queue_size / queue_capacity * 100, 2) if queue_capacity else 0,
        "dropped_event_warning": stats.get("dropped_events", 0) > 0,
        **stats,
    }
