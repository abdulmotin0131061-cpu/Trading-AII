"""Leakage-conscious walk-forward validation for the source bot's ML features.

This evaluates the historical feature/outcome relationship only. It is not a
full strategy backtest, not a profitability guarantee, and never changes the
live model or trades.
"""
from __future__ import annotations

import argparse
import json
import math
from datetime import datetime, timezone
from typing import Any

from .config import settings
from .audit_store import save_validation_run

FEATURE_NAMES = (
    "rsi_norm", "adx_norm", "bb_position", "ema_spread_norm",
    "macd_hist_norm", "vwap_distance_norm", "volume_ratio_norm",
    "atr_pct_norm", "sma20_sma50_norm", "price_sma20_norm",
    "candle_strength", "trend_strength", "directional_confidence_norm",
    "buy_vote_ratio", "sell_vote_ratio",
)


def _sigmoid(value: float) -> float:
    z = max(-30.0, min(30.0, value))
    return 1.0 / (1.0 + math.exp(-z))


def _fit_logistic(rows: list[dict[str, Any]], learning_rate: float = 0.1,
                  l2: float = 0.01, iterations: int = 300):
    width = len(FEATURE_NAMES)
    matrix = [[float(row["features"][name]) for name in FEATURE_NAMES] for row in rows]
    labels = [1.0 if row["result"] == "WIN" else 0.0 for row in rows]
    means = [sum(row[j] for row in matrix) / len(matrix) for j in range(width)]
    stds = []
    for j in range(width):
        variance = sum((row[j] - means[j]) ** 2 for row in matrix) / len(matrix)
        std = math.sqrt(variance)
        stds.append(std if std >= 1e-9 else 1.0)
    standardized = [[(row[j] - means[j]) / stds[j] for j in range(width)] for row in matrix]
    weights = [0.0] * width
    bias = 0.0
    n = len(rows)
    for _ in range(iterations):
        predictions = [_sigmoid(sum(x * w for x, w in zip(row, weights)) + bias)
                       for row in standardized]
        errors = [p - y for p, y in zip(predictions, labels)]
        gradients = [
            sum(standardized[i][j] * errors[i] for i in range(n)) / n + l2 * weights[j]
            for j in range(width)
        ]
        bias_gradient = sum(errors) / n
        weights = [w - learning_rate * g for w, g in zip(weights, gradients)]
        bias -= learning_rate * bias_gradient
    return means, stds, weights, bias


def _predict(row: dict[str, Any], model) -> float:
    means, stds, weights, bias = model
    standardized = [
        (float(row["features"][name]) - means[i]) / stds[i]
        for i, name in enumerate(FEATURE_NAMES)
    ]
    return _sigmoid(sum(x * w for x, w in zip(standardized, weights)) + bias)


def _metrics(labels: list[int], probabilities: list[float]) -> dict[str, Any]:
    n = len(labels)
    if not n:
        return {"sample_count": 0}
    predicted = [1 if p >= 0.5 else 0 for p in probabilities]
    tp = sum(y == 1 and p == 1 for y, p in zip(labels, predicted))
    tn = sum(y == 0 and p == 0 for y, p in zip(labels, predicted))
    fp = sum(y == 0 and p == 1 for y, p in zip(labels, predicted))
    fn = sum(y == 1 and p == 0 for y, p in zip(labels, predicted))
    clipped = [min(1 - 1e-12, max(1e-12, p)) for p in probabilities]
    brier = sum((p - y) ** 2 for p, y in zip(probabilities, labels)) / n
    log_loss = -sum(y * math.log(p) + (1 - y) * math.log(1 - p)
                    for p, y in zip(clipped, labels)) / n
    majority = max(sum(labels), n - sum(labels)) / n
    return {
        "sample_count": n,
        "wins": sum(labels), "losses": n - sum(labels),
        "accuracy_percent": round((tp + tn) / n * 100, 2),
        "majority_baseline_accuracy_percent": round(majority * 100, 2),
        "precision": round(tp / (tp + fp), 4) if tp + fp else None,
        "recall": round(tp / (tp + fn), 4) if tp + fn else None,
        "brier_score": round(brier, 6),
        "log_loss": round(log_loss, 6),
        "confusion_matrix": {"true_positive": tp, "true_negative": tn,
                             "false_positive": fp, "false_negative": fn},
    }


def run_walk_forward(records: list[dict[str, Any]], *, min_train: int = 50,
                     test_window: int = 20, max_folds: int = 5,
                     learning_rate: float = 0.1, l2: float = 0.01,
                     iterations: int = 300) -> dict[str, Any]:
    """Evaluate chronological expanding-window folds with train-only scaling."""
    cleaned = []
    rejected = 0
    for record in records:
        try:
            result = str(record.get("result", "")).upper()
            if result not in {"WIN", "LOSS"}:
                rejected += 1
                continue
            features = record.get("features") or {}
            vector = {name: float(features[name]) for name in FEATURE_NAMES}
            if not all(math.isfinite(value) for value in vector.values()):
                rejected += 1
                continue
            raw_time = record.get("start_time")
            if isinstance(raw_time, datetime):
                stamp = raw_time
            else:
                stamp = datetime.fromisoformat(str(raw_time or "").replace("Z", "+00:00"))
            if stamp.tzinfo is None:
                stamp = stamp.replace(tzinfo=timezone.utc)
            stamp = stamp.astimezone(timezone.utc)
            cleaned.append({
                "start_time": stamp.isoformat(),
                "_sort_time": stamp,
                "result": result, "features": vector,
            })
        except (KeyError, TypeError, ValueError):
            rejected += 1
    if min_train < 10 or test_window < 1 or max_folds < 1:
        raise ValueError("min_train must be >=10, test_window and max_folds must be positive")
    if (not math.isfinite(learning_rate) or learning_rate <= 0
            or not math.isfinite(l2) or l2 < 0 or iterations < 1):
        raise ValueError("learning_rate must be finite and positive; l2 finite and non-negative; iterations positive")
    cleaned.sort(key=lambda row: row["_sort_time"])
    for row in cleaned:
        row.pop("_sort_time", None)
    if len(cleaned) < min_train + 2:
        return {
            "status": "INSUFFICIENT_DATA", "usable_samples": len(cleaned),
            "rejected_rows": rejected, "minimum_training_samples": min_train,
            "test_window": test_window,
            "reason": "not enough valid chronological feature/outcome rows for an out-of-sample fold",
        }

    def extend_to_timestamp_boundary(index: int) -> int:
        # All observations at one timestamp stay on the same side of a fold.
        while (0 < index < len(cleaned)
               and cleaned[index - 1]["start_time"] == cleaned[index]["start_time"]):
            index += 1
        return index

    folds = []
    all_labels: list[int] = []
    all_probabilities: list[float] = []
    train_end = extend_to_timestamp_boundary(min_train)
    while train_end < len(cleaned) and len(folds) < max_folds:
        test_end = extend_to_timestamp_boundary(min(len(cleaned), train_end + test_window))
        test_rows = cleaned[train_end:test_end]
        if not test_rows:
            break
        train_rows = cleaned[:train_end]
        if len({row["result"] for row in train_rows}) < 2:
            train_end = test_end
            continue
        model = _fit_logistic(train_rows, learning_rate=learning_rate,
                              l2=l2, iterations=iterations)
        probabilities = [_predict(row, model) for row in test_rows]
        labels = [1 if row["result"] == "WIN" else 0 for row in test_rows]
        metrics = _metrics(labels, probabilities)
        folds.append({
            "fold": len(folds) + 1,
            "train_count": len(train_rows),
            "test_count": len(test_rows),
            "train_start": train_rows[0]["start_time"],
            "train_end": train_rows[-1]["start_time"],
            "test_start": test_rows[0]["start_time"],
            "test_end": test_rows[-1]["start_time"],
            "metrics": metrics,
        })
        all_labels.extend(labels)
        all_probabilities.extend(probabilities)
        train_end = test_end

    if not folds:
        return {
            "status": "INSUFFICIENT_CLASS_DIVERSITY", "usable_samples": len(cleaned),
            "rejected_rows": rejected, "folds": [],
            "reason": "training windows did not contain both WIN and LOSS classes",
        }
    return {
        "status": "COMPLETED_OUT_OF_SAMPLE_EVALUATION",
        "evaluation_type": "EXPANDING_WINDOW_WALK_FORWARD",
        "usable_samples": len(cleaned), "rejected_rows": rejected,
        "fold_count": len(folds), "folds": folds,
        "model_parameters": {"learning_rate": learning_rate, "l2": l2,
                             "iterations": iterations},
        "pooled_out_of_sample_metrics": _metrics(all_labels, all_probabilities),
        "leakage_controls": {
            "chronological_sort": True,
            "train_precedes_test": True,
            "feature_scaling_fit_on_training_only": True,
            "random_shuffling": False,
            "identical_timestamps_kept_in_same_fold": True,
        },
        "limitations": [
            "Evaluates the stored ML feature/outcome mapping, not the full signal strategy or actual trade execution.",
            "Results can be biased by historical data selection and changing market regimes.",
            "No live model, strategy, or database row is modified.",
            "Passing this evaluation does not prove future profitability.",
        ],
    }


def fetch_readonly_training_records(symbol: str, side: str, timeframe: str,
                                    limit: int = 5000) -> list[dict[str, Any]]:
    if not settings.source_readonly_database_url:
        raise RuntimeError("TRADING_AII_READONLY_DATABASE_URL is required for offline validation")
    if not 100 <= limit <= 50000:
        raise ValueError("limit must be between 100 and 50000")
    import psycopg
    from psycopg.rows import dict_row
    with psycopg.connect(settings.source_readonly_database_url, connect_timeout=8,
                         row_factory=dict_row) as conn:
        with conn.transaction():
            conn.execute("SET TRANSACTION READ ONLY")
            conn.execute("SET LOCAL statement_timeout = '15000ms'")
            conn.execute("SELECT 1").fetchone()
            rows = conn.execute(
                """SELECT setup_features, result, start_time
                   FROM trades
                   WHERE symbol=%s AND timeframe=%s AND side=%s
                     AND status='COMPLETED' AND result IN ('WIN','LOSS')
                   ORDER BY start_time DESC LIMIT %s""",
                (symbol, timeframe, side, limit),
            ).fetchall()
    records = []
    for row in reversed(rows):
        features = row.get("setup_features")
        if isinstance(features, str):
            try:
                features = json.loads(features)
            except ValueError:
                features = None
        stamp = row.get("start_time")
        records.append({
            "features": features,
            "result": row.get("result"),
            "start_time": stamp.isoformat() if hasattr(stamp, "isoformat") else str(stamp or ""),
        })
    return records


def run_source_walk_forward(
    symbol: str, side: str, timeframe: str, *, limit: int = 5000,
    min_train: int = 50, test_window: int = 20,
    learning_rate: float = 0.1, l2: float = 0.01, iterations: int = 300,
) -> dict[str, Any]:
    """Run and persist a read-only walk-forward evaluation for one market/side."""
    symbol = symbol.strip().upper()
    side = side.strip().upper()
    timeframe = timeframe.strip()
    if not symbol or len(symbol) > 32 or any(ch not in "ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789/_-." for ch in symbol):
        raise ValueError("symbol contains unsupported characters")
    if side not in {"BUY", "SELL"}:
        raise ValueError("side must be BUY or SELL")
    if not timeframe or len(timeframe) > 16:
        raise ValueError("timeframe must be 1-16 characters")

    rows = fetch_readonly_training_records(symbol, side, timeframe, limit)
    report = run_walk_forward(
        rows, min_train=min_train, test_window=test_window,
        learning_rate=learning_rate, l2=l2, iterations=iterations,
    )
    report.update({
        "symbol": symbol, "side": side, "timeframe": timeframe,
        "source": "read_only_completed_trade_history",
    })
    if settings.audit_database_url:
        save_validation_run(symbol, side, timeframe, report)
        report["persistence_status"] = "SAVED_TO_GUARDIAN_DATABASE"
    else:
        report["persistence_status"] = "NOT_SAVED: GUARDIAN_DATABASE_URL is not configured"
    return report


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--symbol", required=True)
    parser.add_argument("--side", required=True, choices=["BUY", "SELL"])
    parser.add_argument("--timeframe", default="1m")
    parser.add_argument("--limit", type=int, default=5000)
    parser.add_argument("--min-train", type=int, default=50)
    parser.add_argument("--test-window", type=int, default=20)
    parser.add_argument("--learning-rate", type=float, default=0.1)
    parser.add_argument("--l2", type=float, default=0.01)
    parser.add_argument("--iterations", type=int, default=300)
    args = parser.parse_args()
    report = run_source_walk_forward(
        args.symbol, args.side, args.timeframe, limit=args.limit,
        min_train=args.min_train, test_window=args.test_window,
        learning_rate=args.learning_rate, l2=args.l2, iterations=args.iterations,
    )
    print(json.dumps(report, indent=2, default=str))


if __name__ == "__main__":
    main()
