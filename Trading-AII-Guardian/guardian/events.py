"""Structured event contract for one-by-one calculation auditing."""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from typing import Any
from uuid import uuid4


@dataclass
class TraceEvent:
    event_type: str
    component: str
    operation: str
    trace_id: str
    event_id: str = field(default_factory=lambda: str(uuid4()))
    parent_event_id: str | None = None
    occurred_at: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
    symbol: str | None = None
    timeframe: str | None = None
    code_version: str | None = None
    inputs: dict[str, Any] = field(default_factory=dict)
    parameters: dict[str, Any] = field(default_factory=dict)
    intermediates: dict[str, Any] = field(default_factory=dict)
    outputs: dict[str, Any] = field(default_factory=dict)
    decision: dict[str, Any] = field(default_factory=dict)
    status: str = "ok"
    error: dict[str, Any] = field(default_factory=dict)
    duration_ms: float | None = None
    data_quality: dict[str, Any] = field(default_factory=dict)
    metadata: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def new_trace_id() -> str:
    return str(uuid4())
