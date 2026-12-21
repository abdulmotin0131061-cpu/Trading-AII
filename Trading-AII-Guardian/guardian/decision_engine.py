"""Side-effect-free copy of Trading-AII's final evidence aggregation rule.

This module intentionally contains no database, API, Telegram, environment,
or source-bot imports. Keep parity with main.py::make_final_decision explicit.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Mapping


@dataclass(frozen=True)
class DecisionConfig:
    indicator_weight: float = 0.5
    historical_weight: float = 0.3
    ml_weight: float = 0.2
    minimum_combined_confidence: float = 60.0
    historical_veto_win_rate: float = 35.0


def _clamp(value: Any, low: float = 0.0, high: float = 1.0) -> float:
    try:
        return float(max(low, min(high, value)))
    except (TypeError, ValueError):
        return low


def evaluate_final_decision(
    side: str,
    indicator_confidence: float,
    historical_evidence: Mapping[str, Any] | None,
    ml_result: Mapping[str, Any] | None,
    config: DecisionConfig = DecisionConfig(),
) -> dict[str, Any]:
    """Purely evaluate the existing indicator/history/ML weighted gate.

    Semantics intentionally mirror main.py::make_final_decision:
    - indicator layer is always available (with clamping);
    - historical is eligible only for MODERATE/STRONG with a rate;
    - ML is eligible only when status is AVAILABLE and probability exists;
    - available weights are renormalized;
    - STRONG historical evidence below veto threshold blocks the trade;
    - the result shape matches the source bot's public return fields.
    """
    historical_evidence = historical_evidence or {}
    ml_result = ml_result or {}

    indicator_value = _clamp(indicator_confidence, 0.0, 100.0)
    components = [("indicator", indicator_value, config.indicator_weight)]

    hist_status = historical_evidence.get("evidence_status", "INSUFFICIENT")
    hist_rate = historical_evidence.get("recent_weighted_win_rate")
    hist_eligible = hist_status in {"MODERATE", "STRONG"} and hist_rate is not None
    hist_value = _clamp(hist_rate, 0.0, 100.0) if hist_eligible else None
    components.append(("historical", hist_value,
                       config.historical_weight if hist_eligible else 0.0))

    ml_status = ml_result.get("status")
    ml_probability = ml_result.get("probability")
    ml_eligible = ml_status == "AVAILABLE" and ml_probability is not None
    ml_value = _clamp(ml_probability, 0.0, 100.0) if ml_eligible else None
    components.append(("ml", ml_value, config.ml_weight if ml_eligible else 0.0))

    total_weight = sum(weight for _, value, weight in components if value is not None)
    weighted_numerator = sum(
        value * weight for _, value, weight in components if value is not None
    )
    if total_weight <= 0:
        combined_confidence = indicator_value
    else:
        combined_confidence = weighted_numerator / total_weight

    veto = (
        hist_status == "STRONG"
        and hist_rate is not None
        and hist_rate < config.historical_veto_win_rate
    )
    confidence_passed = combined_confidence >= config.minimum_combined_confidence
    decision = side if (not veto and confidence_passed) else "NO_TRADE"

    return {
        "decision": decision,
        "combined_confidence": round(float(combined_confidence), 2),
        "historical_vetoed": bool(veto),
        "components": {
            name: (round(value, 2) if value is not None else None)
            for name, value, _ in components
        },
    }
