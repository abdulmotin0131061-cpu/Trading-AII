# Calculation Trace Contract

## Non-negotiable requirement

Every calculation that can affect a trading decision must emit a trace event. Function-level entry/exit logs alone are insufficient: the calculation's actual inputs, parameters, intermediate values, outputs, rounding and downstream contribution must be visible.

## Required fields per calculation

- Stable component name, e.g. `indicator.rsi`, `indicator.ema_fast`, `decision.weighted_vote`.
- Operation/function name and code version/commit.
- Trace ID shared by all events for one signal; parent event ID to connect nested steps.
- Symbol, timeframe and UTC timestamp.
- Exact inputs and parameters (or immutable, content-addressed data reference).
- Intermediate values used by the formula.
- Raw output and rounded output, where both exist.
- Duration, status and exception details.
- Data-quality flags and missing/stale-data checks.

## Coverage map to implement in Trading-AII

| Stage | Trace components |
|---|---|
| Market data | request, response, provider status, candle timestamps, validation, stale-data rejection |
| Data preparation | sort, deduplicate, missing values, resample, selected rows, close/high/low/volume arrays |
| Indicators | every EMA/RSI/MACD/ADX/Bollinger/VWAP/ATR/candle calculation, including parameters and intermediate arrays/last values |
| Feature/votes | indicator-to-side mapping, weight, accuracy factor, adjusted weight, contribution |
| Filters | every threshold comparison, observed value, result and rejection reason |
| Aggregation | buy score, sell score, denominator, normalization, conflict score and confidence formula |
| Decision | all gates, NO_TRADE reason, final side and expiry/time recommendation |
| Signal output | exact price source, entry timestamp, message payload, send status |
| Outcome | result data source, entry/exit price, expiry timestamp, payout/return assumptions, result and verification status |

## Example instrumentation

```python
from guardian.trace import trace_step

with trace_step(
    component="indicator.rsi",
    operation="wilder_rsi",
    trace_id=signal_trace_id,
    symbol=symbol,
    timeframe="1min",
    code_version=git_commit,
    inputs={"close": close_prices},
    parameters={"period": 14},
) as audit:
    # Record the exact intermediates actually used by your RSI implementation.
    delta = close_prices.diff()
    audit["intermediates"]["delta"] = delta
    gain = delta.clip(lower=0)
    loss = -delta.clip(upper=0)
    audit["intermediates"]["gain"] = gain
    audit["intermediates"]["loss"] = loss
    result = calculate_rsi_from_existing_logic(close_prices, period=14)
    audit["outputs"]["rsi"] = result
```

The example is illustrative: do not replace the existing indicator implementation with this example. Instrument the actual implementation so that logging cannot change trading behaviour.

## Completeness rule

For each emitted signal, Guardian should calculate expected trace coverage from the code's declared pipeline. If any required component is absent, mark the audit **INCOMPLETE** and do not claim that the signal's calculations were fully verified.

## Security and size

Never log API keys, Telegram tokens, database passwords, authorization headers, or other credentials. For large candle arrays, persist a compressed immutable payload separately and log its SHA-256, row count and storage reference. Do not silently truncate calculation evidence and then label it complete.
