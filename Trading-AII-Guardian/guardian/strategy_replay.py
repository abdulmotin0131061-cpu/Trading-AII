"""Offline historical-similarity and ML replay of Trading-AII formulae.

No database, source bot, network, credential, Telegram or broker imports.
Callers must supply a point-in-time candidate snapshot and completed outcomes.
"""
from __future__ import annotations

from datetime import datetime, timezone
import json
import math
from typing import Any, Iterable, Mapping, Sequence

FEATURE_NAMES = (
    "rsi_norm", "adx_norm", "bb_position", "ema_spread_norm",
    "macd_hist_norm", "vwap_distance_norm", "volume_ratio_norm",
    "atr_pct_norm", "sma20_sma50_norm", "price_sma20_norm",
    "candle_strength", "trend_strength", "directional_confidence_norm",
    "buy_vote_ratio", "sell_vote_ratio",
)
SIMILARITY_WEIGHTS = {
    "rsi_norm": 1.00, "adx_norm": 0.70, "bb_position": 0.90,
    "ema_spread_norm": 1.00, "macd_hist_norm": 1.00,
    "vwap_distance_norm": 0.90, "volume_ratio_norm": 0.50,
    "atr_pct_norm": 0.60, "sma20_sma50_norm": 0.90,
    "price_sma20_norm": 0.70, "candle_strength": 0.50,
    "trend_strength": 0.70, "directional_confidence_norm": 0.80,
    "buy_vote_ratio": 0.70, "sell_vote_ratio": 0.70,
}


def _number(value: Any, default: float = 0.0) -> float:
    try:
        result = float(value)
    except (TypeError, ValueError, OverflowError):
        return default
    return result if math.isfinite(result) else default


def _clamp(value: float, low: float, high: float) -> float:
    return max(low, min(high, value))


def normalize_feature(name: str, value: Any) -> dict[str, Any]:
    """Mirror main.py::_normalise_feature, retaining formula evidence."""
    x = _number(value)
    formula, bounds, pre_clamp = "identity", None, x
    if name == "rsi_norm":
        formula, bounds = "(x - 50) / 50", [-1.0, 1.0]
        pre_clamp = (x - 50.0) / 50.0
        result = _clamp(pre_clamp, -1.0, 1.0)
    elif name == "adx_norm":
        formula, bounds = "x / 50", [0.0, 2.0]
        pre_clamp = x / 50.0
        result = _clamp(pre_clamp, 0.0, 2.0)
    elif name in {"bb_position", "buy_vote_ratio", "sell_vote_ratio"}:
        formula, bounds = "clamp(x)", [0.0, 1.0]
        result = _clamp(x, 0.0, 1.0)
    elif name in {"ema_spread_norm", "macd_hist_norm", "vwap_distance_norm",
                  "sma20_sma50_norm", "price_sma20_norm"}:
        formula, bounds = "clamp(x)", [-1.0, 1.0]
        result = _clamp(x, -1.0, 1.0)
    elif name == "volume_ratio_norm":
        formula, bounds = "(x - 1) / 2", [0.0, 2.0]
        pre_clamp = (x - 1.0) / 2.0
        result = _clamp(pre_clamp, 0.0, 2.0)
    elif name == "atr_pct_norm":
        formula, bounds = "x / 0.5", [0.0, 3.0]
        pre_clamp = x / 0.5
        result = _clamp(pre_clamp, 0.0, 3.0)
    elif name in {"candle_strength", "trend_strength", "directional_confidence_norm"}:
        formula, bounds = "clamp(x)", [0.0, 1.0]
        result = _clamp(x, 0.0, 1.0)
    else:
        result = x
    return {"feature": name, "raw_value": value, "safe_value": x,
            "formula": formula, "pre_clamp": pre_clamp,
            "clamp_bounds": bounds, "normalized_value": result,
            "was_clamped": result != pre_clamp}


def normalize_feature_set(raw: Mapping[str, Any]) -> dict[str, Any]:
    details = [normalize_feature(name, raw.get(name, 0.0)) for name in FEATURE_NAMES]
    return {"features": {item["feature"]: item["normalized_value"] for item in details},
            "details": details, "feature_count": len(details)}


def feature_distance(left: Mapping[str, Any], right: Mapping[str, Any],
                     weights: Mapping[str, float] = SIMILARITY_WEIGHTS) -> dict[str, Any]:
    if not isinstance(left, Mapping) or not isinstance(right, Mapping):
        raise ValueError("both feature sets must be mappings")
    terms, weighted_sum, weight_sum = [], 0.0, 0.0
    for name, weight in weights.items():
        a, b = _number(left.get(name), float("nan")), _number(right.get(name), float("nan"))
        if not math.isfinite(a) or not math.isfinite(b):
            terms.append({"feature": name, "left": None if not math.isfinite(a) else a,
                          "right": None if not math.isfinite(b) else b,
                          "weight": weight, "used": False, "reason": "non_finite_feature"})
            continue
        difference = abs(a - b)
        contribution = float(weight) * difference
        terms.append({"feature": name, "left": a, "right": b, "weight": weight,
                      "absolute_difference": difference,
                      "weighted_contribution": contribution, "used": True})
        weighted_sum += contribution
        weight_sum += float(weight)
    distance = weighted_sum / weight_sum if weight_sum > 0 else None
    return {"distance": distance, "weighted_sum": weighted_sum,
            "weight_sum": weight_sum, "terms": terms,
            "within_threshold": distance is not None}


def _parse_time(value: Any) -> datetime | None:
    if isinstance(value, datetime):
        parsed = value
    elif isinstance(value, str):
        try:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return None
    else:
        return None
    if parsed.tzinfo is None:
        return None
    return parsed.astimezone(timezone.utc)


def replay_historical_evidence(
    current_features: Mapping[str, Any], candidates: Sequence[Mapping[str, Any]], *,
    symbol: str, side: str, timeframe: str, decision_time: datetime,
    distance_threshold: float = 0.42, top_n: int = 500,
    half_life_days: float = 30.0, minimum_samples: int = 20,
    strong_sample_minimum: float = 100.0,
) -> dict[str, Any]:
    """Replay similarity/ranking/recency math over a bounded, prefiltered snapshot.

    Only completed WIN/LOSS records strictly before decision_time are admitted.
    Database candidate selection and its SQL query are deliberately outside.
    """
    cutoff = _parse_time(decision_time)
    if cutoff is None:
        raise ValueError("decision_time must be timezone-aware")
    if not math.isfinite(distance_threshold) or distance_threshold <= 0:
        raise ValueError("distance_threshold must be finite and positive")
    if top_n < 1 or half_life_days <= 0 or minimum_samples < 1:
        raise ValueError("top_n, half_life_days and minimum_samples must be positive")
    strong_sample_minimum = max(float(minimum_samples), float(strong_sample_minimum))

    eligible, excluded = [], []
    for row in candidates:
        row_time = _parse_time(row.get("start_time"))
        reason = None
        if row.get("symbol") != symbol or row.get("side") != side or row.get("timeframe") != timeframe:
            reason = "market_key_mismatch"
        elif row_time is None:
            reason = "missing_or_naive_start_time"
        elif row_time >= cutoff:
            reason = "not_strictly_before_decision_time"
        elif row.get("status", "COMPLETED") != "COMPLETED":
            reason = "outcome_not_completed"
        elif row.get("result") not in {"WIN", "LOSS"}:
            reason = "non_decisive_or_invalid_outcome"
        if reason:
            excluded.append({"candidate_id": row.get("id"), "reason": reason})
            continue
        raw = row.get("setup_features")
        if isinstance(raw, str):
            try:
                raw = json.loads(raw)
            except (TypeError, ValueError):
                excluded.append({"candidate_id": row.get("id"), "reason": "invalid_feature_json"})
                continue
        if not isinstance(raw, Mapping):
            excluded.append({"candidate_id": row.get("id"), "reason": "features_not_mapping"})
            continue
        evidence = feature_distance(current_features, raw)
        distance = evidence["distance"]
        if distance is None or not math.isfinite(distance):
            excluded.append({"candidate_id": row.get("id"), "reason": "no_valid_features"})
        elif distance <= distance_threshold:
            eligible.append({"distance": distance, "row": row,
                             "feature_terms": evidence["terms"]})
        else:
            excluded.append({"candidate_id": row.get("id"), "reason": "above_distance_threshold",
                             "distance": distance})
    eligible.sort(key=lambda item: item["distance"])
    selected = eligible[:top_n]
    denominator = max(distance_threshold, 1e-9)
    weights, outcomes, similarities, trades = [], [], [], []
    for item in selected:
        row = item["row"]
        start = _parse_time(row["start_time"])
        age_days = max(0.0, (cutoff - start).total_seconds() / 86400.0)
        recency = 0.5 ** (age_days / half_life_days)
        raw_similarity = 1.0 - item["distance"] / denominator
        similarity_weight = _clamp(raw_similarity, 0.05, 1.0)
        combined = recency * similarity_weight
        similarity = 1.0 - _clamp(item["distance"] / denominator, 0.0, 1.0)
        weights.append(combined)
        outcomes.append(1.0 if row["result"] == "WIN" else 0.0)
        similarities.append(similarity)
        trades.append({"trade_id": row.get("id"), "result": row["result"],
                       "age_days": age_days, "distance": item["distance"],
                       "recency_weight": recency,
                       "similarity_denominator": denominator,
                       "raw_similarity_weight": raw_similarity,
                       "similarity_weight": similarity_weight,
                       "combined_weight": combined, "similarity_score": similarity,
                       "feature_contributions": item["feature_terms"]})
    total = sum(weights)
    wins = sum(w * y for w, y in zip(weights, outcomes))
    losses = total - wins
    squares = sum(w * w for w in weights)
    ess = total * total / squares if squares > 0 else 0.0
    rate = wins / total * 100.0 if total > 0 else None
    status = ("INSUFFICIENT" if ess <= 0 else "WEAK" if ess < minimum_samples
              else "MODERATE" if ess < strong_sample_minimum else "STRONG")
    return {
        "status": "VALID" if len(selected) >= minimum_samples else "INSUFFICIENT_DATA",
        "count": len(selected), "wins": sum(x == 1.0 for x in outcomes),
        "losses": sum(x == 0.0 for x in outcomes),
        "win_rate": (sum(outcomes) / len(outcomes) * 100.0
                     if len(selected) >= minimum_samples else None),
        "best_distance": selected[0]["distance"] if selected else None,
        "average_distance": (sum(x["distance"] for x in selected) / len(selected)
                             if selected else None),
        "weighted_wins": wins, "weighted_losses": losses,
        "recent_weighted_win_rate": rate, "effective_sample_size": ess,
        "average_similarity": sum(similarities) / len(similarities) if similarities else None,
        "best_similarity": max(similarities) if similarities else None,
        "evidence_status": status, "selected_trades": trades,
        "excluded_candidates": excluded,
        "audit": {"candidate_count": len(candidates), "eligible_count": len(eligible),
                  "selected_count": len(selected), "top_n": top_n,
                  "strict_time_cutoff": cutoff.isoformat(),
                  "lookahead_prevention": True},
    }


def _sigmoid(value: float) -> float:
    clipped = _clamp(value, -30.0, 30.0)
    return 1.0 / (1.0 + math.exp(-clipped))


def fit_logistic_regression(
    rows: Sequence[Mapping[str, Any]], *,
    feature_names: Sequence[str] = FEATURE_NAMES,
    minimum_samples: int = 50, l2: float = 0.01,
    learning_rate: float = 0.1, iterations: int = 300,
) -> dict[str, Any]:
    """Mirror source batch-gradient logistic fit; labels must be completed WIN/LOSS."""
    if minimum_samples < 1 or iterations < 1 or learning_rate <= 0 or l2 < 0:
        raise ValueError("invalid training configuration")
    if not math.isfinite(learning_rate) or not math.isfinite(l2):
        raise ValueError("training parameters must be finite")
    matrix, labels, excluded = [], [], []
    for row in rows:
        if row.get("status", "COMPLETED") != "COMPLETED" or row.get("result") not in {"WIN", "LOSS"}:
            excluded.append({"id": row.get("id"), "reason": "not_completed_decisive_outcome"})
            continue
        features = row.get("setup_features")
        if isinstance(features, str):
            try:
                features = json.loads(features)
            except (TypeError, ValueError):
                excluded.append({"id": row.get("id"), "reason": "invalid_feature_json"})
                continue
        if not isinstance(features, Mapping):
            excluded.append({"id": row.get("id"), "reason": "features_not_mapping"})
            continue
        vector = [_number(features.get(name)) for name in feature_names]
        if not all(math.isfinite(v) for v in vector):
            excluded.append({"id": row.get("id"), "reason": "non_finite_feature"})
            continue
        matrix.append(vector)
        labels.append(1.0 if row["result"] == "WIN" else 0.0)
    counts = {"WIN": sum(y == 1.0 for y in labels), "LOSS": sum(y == 0.0 for y in labels)}
    if len(matrix) < minimum_samples:
        return {"status": "INSUFFICIENT_TRAINING_DATA", "samples": len(matrix),
                "class_counts": counts, "excluded": excluded}
    if len(set(labels)) < 2:
        return {"status": "INSUFFICIENT_CLASS_DIVERSITY", "samples": len(matrix),
                "class_counts": counts, "excluded": excluded}

    n, p = len(matrix), len(feature_names)
    means = [sum(row[j] for row in matrix) / n for j in range(p)]
    stds = []
    for j in range(p):
        variance = sum((row[j] - means[j]) ** 2 for row in matrix) / n
        stds.append(math.sqrt(variance))
    stds = [1.0 if value < 1e-9 else value for value in stds]
    standardized = [[(row[j] - means[j]) / stds[j] for j in range(p)] for row in matrix]
    weights = [0.0] * p
    bias = 0.0
    iteration_evidence = []
    for iteration in range(iterations):
        predictions = [_sigmoid(sum(x * w for x, w in zip(row, weights)) + bias)
                       for row in standardized]
        errors = [prediction - label for prediction, label in zip(predictions, labels)]
        gradients = [
            sum(standardized[i][j] * errors[i] for i in range(n)) / n + l2 * weights[j]
            for j in range(p)
        ]
        grad_bias = sum(errors) / n
        before = list(weights)
        bias_before = bias
        weights = [w - learning_rate * grad for w, grad in zip(weights, gradients)]
        bias -= learning_rate * grad_bias
        iteration_evidence.append({
            "iteration": iteration + 1, "prediction_mean": sum(predictions) / n,
            "prediction_min": min(predictions), "prediction_max": max(predictions),
            "error_mean": grad_bias,
            "gradient_weight_l2_norm": math.sqrt(sum(g * g for g in gradients)),
            "gradient_bias": grad_bias, "gradient_weights": gradients,
            "weights_before_update": before, "bias_before_update": bias_before,
            "weights_after_update": weights, "bias_after_update": bias,
        })
    final_predictions = [
        _sigmoid(sum(x * w for x, w in zip(row, weights)) + bias)
        for row in standardized
    ]
    accuracy = sum((p >= 0.5) == (y == 1.0)
                   for p, y in zip(final_predictions, labels)) / n
    raw_weights = [weights[j] / stds[j] for j in range(p)]
    raw_bias = bias - sum(means[j] * raw_weights[j] for j in range(p))
    return {
        "status": "TRAINED", "weights": raw_weights, "bias": raw_bias,
        "feature_names": list(feature_names), "training_samples": n,
        "class_counts": counts, "train_accuracy": accuracy,
        "feature_mean": means, "feature_std_after_floor": stds,
        "standardized_weights": weights, "standardized_bias": bias,
        "iterations": iteration_evidence, "excluded": excluded,
        "data_quality": {"metric_scope": "in_sample_training_only",
                         "out_of_sample_validation": "NOT_PERFORMED",
                         "probability_calibration": "NOT_ESTABLISHED"},
    }


def predict_logistic_model(model: Mapping[str, Any] | None,
                           features: Mapping[str, Any], *,
                           minimum_samples: int = 50,
                           enabled: bool = True) -> dict[str, Any]:
    if not enabled:
        return {"status": "DISABLED", "probability": None}
    if not model:
        return {"status": "UNAVAILABLE", "probability": None}
    samples = int(model.get("training_samples", 0))
    if samples < minimum_samples:
        return {"status": "INSUFFICIENT_TRAINING_DATA", "probability": None}
    names = model.get("feature_names") or FEATURE_NAMES
    weights = model.get("weights")
    try:
        if isinstance(weights, str):
            weights = json.loads(weights)
        if isinstance(names, str):
            names = json.loads(names)
        weights = [float(value) for value in weights]
        vector = [_number(features.get(name)) for name in names]
        if len(weights) != len(vector) or not all(math.isfinite(x) for x in weights + vector):
            raise ValueError("invalid model vector")
        bias = float(model.get("bias", 0.0))
        if not math.isfinite(bias):
            raise ValueError("invalid model bias")
        contributions = [x * w for x, w in zip(vector, weights)]
        logit = sum(contributions) + bias
        probability = _sigmoid(logit) * 100.0
    except (TypeError, ValueError, OverflowError, json.JSONDecodeError):
        return {"status": "UNAVAILABLE", "probability": None,
                "reason": "invalid_model_or_feature_vector"}
    return {
        "status": "AVAILABLE", "probability": probability,
        "training_samples": samples, "train_accuracy": _number(model.get("train_accuracy"), None),
        "evidence": {"feature_names": list(names), "features": vector,
                    "weights": weights, "weighted_contributions": contributions,
                    "dot_product": sum(contributions), "bias": bias, "logit": logit,
                    "sigmoid_probability_0_to_1": probability / 100.0,
                    "calibration": "NOT_ESTABLISHED"},
    }


def build_setup_features_from_snapshot(
    close: Sequence[float], indicator: Mapping[str, Any], *,
    volume: Sequence[float] | None = None,
    high: Sequence[float] | None = None,
    low: Sequence[float] | None = None,
    atr_period: int = 14,
) -> dict[str, Any]:
    """Recreate main.py::build_setup_features from a bounded closed-candle snapshot.

    Indicator keys expected: rsi, adx_val, vwap, upper, lower,
    directional_votes, confidence, candle_strength, trend_strength.
    """
    closes = [_number(value, float("nan")) for value in close]
    if not closes or not all(math.isfinite(value) and value > 0 for value in closes):
        raise ValueError("close must contain finite positive prices")
    if (high is None) != (low is None):
        raise ValueError("high and low must be supplied together")
    highs = [_number(value, float("nan")) for value in high] if high is not None else None
    lows = [_number(value, float("nan")) for value in low] if low is not None else None
    if highs is not None:
        if len(highs) != len(closes) or len(lows) != len(closes):
            raise ValueError("high and low must align with close")
        if not all(math.isfinite(v) and v > 0 for v in highs + lows):
            raise ValueError("high and low must be finite positive prices")
        if any(h < l for h, l in zip(highs, lows)):
            raise ValueError("high cannot be below low")
    if isinstance(atr_period, bool) or not isinstance(atr_period, int) or atr_period < 1:
        raise ValueError("atr_period must be a positive integer")
    if volume is not None:
        volumes = [_number(value, float("nan")) for value in volume]
        if len(volumes) != len(closes) or not all(math.isfinite(v) and v >= 0 for v in volumes):
            raise ValueError("volume must align with close and be finite/non-negative")
    else:
        volumes = None

    def mean_last(values: Sequence[float], period: int) -> float:
        return sum(values[-period:]) / period if len(values) >= period else float("nan")

    def ema(values: Sequence[float], span: int) -> list[float]:
        alpha = 2.0 / (span + 1.0)
        output = [values[0]]
        for value in values[1:]:
            output.append(alpha * value + (1.0 - alpha) * output[-1])
        return output

    price = closes[-1]
    sma20 = mean_last(closes, 20)
    sma50 = mean_last(closes, 50)
    ema5 = ema(closes, 5)[-1]
    ema13 = ema(closes, 13)[-1]
    ema_spread = (ema5 - ema13) / max(abs(price), 1e-12)
    ema12_series, ema26_series = ema(closes, 12), ema(closes, 26)
    macd_line = [a - b for a, b in zip(ema12_series, ema26_series)]
    macd_signal = ema(macd_line, 9)
    hist_value = macd_line[-1] - macd_signal[-1]

    true_range = None
    if highs is not None and lows is not None:
        true_range = []
        for i in range(len(closes)):
            terms = [highs[i] - lows[i]]
            if i > 0:
                terms.extend([abs(highs[i] - closes[i - 1]),
                              abs(lows[i] - closes[i - 1])])
            true_range.append(max(terms))
        atr_series = [
            (sum(true_range[i - atr_period + 1:i + 1]) / atr_period
             if i + 1 >= atr_period else None)
            for i in range(len(true_range))
        ]
        atr_value = atr_series[-1] if atr_series[-1] is not None else 0.0
    else:
        atr_value = _number(indicator.get("atr"), 0.0)
        atr_series = None
    atr_pct = atr_value / max(price, 1e-12) * 100.0

    volume_ratio = 1.0
    if volumes is not None and sum(volumes) > 0:
        average_volume = mean_last(volumes, 20)
        if math.isfinite(average_volume) and average_volume > 0:
            volume_ratio = volumes[-1] / average_volume

    vwap = _number(indicator.get("vwap"), float("nan"))
    vwap_distance = ((price - vwap) / max(abs(vwap), 1e-12)
                     if math.isfinite(vwap) else 0.0)
    upper = _number(indicator.get("upper"), float("nan"))
    lower = _number(indicator.get("lower"), float("nan"))
    bb_position = ((price - lower) / max(upper - lower, 1e-12)
                   if math.isfinite(upper) and math.isfinite(lower) else 0.5)
    votes = indicator.get("directional_votes") or {}
    buy_votes = _number(votes.get("BUY"), 0.0)
    sell_votes = _number(votes.get("SELL"), 0.0)
    total_votes = max(buy_votes + sell_votes, 1.0)
    raw = {
        "rsi_norm": indicator.get("rsi", 50.0),
        "adx_norm": indicator.get("adx_val", 0.0),
        "bb_position": bb_position,
        "ema_spread_norm": ema_spread,
        "macd_hist_norm": hist_value / max(abs(price), 1e-12) * 100.0,
        "vwap_distance_norm": vwap_distance,
        "volume_ratio_norm": volume_ratio,
        "atr_pct_norm": atr_pct,
        "sma20_sma50_norm": ((sma20 - sma50) / max(abs(price), 1e-12)
                             if math.isfinite(sma20) and math.isfinite(sma50) else 0.0),
        "price_sma20_norm": ((price - sma20) / max(abs(price), 1e-12)
                             if math.isfinite(sma20) else 0.0),
        "candle_strength": indicator.get("candle_strength", 0.0),
        "trend_strength": indicator.get("trend_strength", 0.0),
        "directional_confidence_norm": _number(indicator.get("confidence"), 0.0) / 100.0,
        "buy_vote_ratio": buy_votes / total_votes,
        "sell_vote_ratio": sell_votes / total_votes,
    }
    normalized = normalize_feature_set(raw)
    normalized["raw_features"] = raw
    normalized["intermediates"] = {
        "price": price, "sma20": sma20 if math.isfinite(sma20) else None,
        "sma50": sma50 if math.isfinite(sma50) else None,
        "ema5": ema5, "ema13": ema13, "ema_spread": ema_spread,
        "ema12": ema12_series[-1], "ema26": ema26_series[-1],
        "macd_line": macd_line[-1], "macd_signal": macd_signal[-1],
        "macd_histogram": hist_value, "true_range": true_range,
        "atr_series": atr_series, "atr_value": atr_value,
        "atr_percent": atr_pct, "volume_ratio": volume_ratio,
        "vwap_distance": vwap_distance, "bollinger_position": bb_position,
        "buy_vote_count": buy_votes, "sell_vote_count": sell_votes,
        "total_directional_votes": total_votes,
    }
    normalized["parity_note"] = (
        "ATR is recomputed with source rolling true-range semantics from supplied OHLC; "
        "when high/low are omitted, the explicit source ATR snapshot is used."
    )
    return normalized


def train_ml_point_in_time(
    rows: Sequence[Mapping[str, Any]], *, symbol: str, side: str,
    timeframe: str, decision_time: datetime,
    feature_names: Sequence[str] = FEATURE_NAMES,
    minimum_samples: int = 50, l2: float = 0.01,
    learning_rate: float = 0.1, iterations: int = 300,
) -> dict[str, Any]:
    """Apply source model's per-market and strict-before-now training boundary."""
    cutoff = _parse_time(decision_time)
    if cutoff is None:
        raise ValueError("decision_time must be timezone-aware")
    selected, excluded = [], []
    for row in rows:
        row_time = _parse_time(row.get("start_time"))
        if row.get("symbol") != symbol or row.get("side") != side or row.get("timeframe") != timeframe:
            excluded.append({"id": row.get("id"), "reason": "market_key_mismatch"})
        elif row_time is None:
            excluded.append({"id": row.get("id"), "reason": "missing_or_naive_start_time"})
        elif row_time >= cutoff:
            excluded.append({"id": row.get("id"), "reason": "not_strictly_before_training_time"})
        elif row.get("status", "COMPLETED") != "COMPLETED":
            excluded.append({"id": row.get("id"), "reason": "outcome_not_completed"})
        elif row.get("result") not in {"WIN", "LOSS"}:
            excluded.append({"id": row.get("id"), "reason": "non_decisive_or_invalid_outcome"})
        else:
            selected.append(row)
    result = fit_logistic_regression(
        selected, feature_names=feature_names, minimum_samples=minimum_samples,
        l2=l2, learning_rate=learning_rate, iterations=iterations,
    )
    result["point_in_time_audit"] = {
        "input_rows": len(rows), "eligible_rows": len(selected),
        "excluded_rows": excluded, "symbol": symbol, "side": side,
        "timeframe": timeframe, "training_cutoff": cutoff.isoformat(),
        "strict_before_cutoff_enforced": True,
    }
    return result
