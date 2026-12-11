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


## Source-bot integration adapter (Phase 3)

The repository's current source entry point is `main.py`. The following
functions are known integration boundaries in that file:

- `get_market_data(symbol, api_key, outputsize=100)`: record request metadata
  (provider, symbol, interval, requested row count), response status, candle
  timestamps, row count, validation and a SHA-256 fingerprint. Never record
  `api_key`, request headers or full credential-bearing URLs.
- `calculate_indicators(values, symbol=...)`: add one event for each actual
  indicator calculation inside this function, not just one event around the
  whole function. Capture the real parameters, intermediate series/last
  values, raw output and rounded output for RSI, EMA, MACD, ADX, Bollinger,
  VWAP, ATR, candle and trend calculations that are actually executed.
- `fetch_and_analyze_batch(symbols_chunk, api_key)`: create one trace ID for
  each symbol analysis and connect data, indicators, historical evidence,
  ML, final decision and signal events with that ID. Do not log the API key.
- `run_scanner()`: record scheduling, symbols attempted/skipped and the
  reason for every skip.
- `check_result()`: record the result data source, actual observation
  timestamps/prices, expiry comparison, retries and final verification state.

The bridge is available as `guardian.bridge.record_stage`,
`guardian.bridge.timed_stage`, `guardian.bridge.new_signal_trace_id` and
`guardian.bridge.data_fingerprint`. Example for an existing calculation:

```python
from guardian.bridge import record_stage, new_signal_trace_id

trace_id = new_signal_trace_id()
# Keep the original calculation exactly as it is.
rsi_value = existing_rsi_calculation(close_series, period=14)
record_stage(
    trace_id=trace_id,
    component="indicator.rsi",
    operation="existing_rsi_calculation",
    symbol=symbol,
    timeframe="1min",
    inputs={"last_close_values": close_series.tail(20).tolist()},
    parameters={"period": 14},
    intermediates={"...": "..."},  # fill with the actual variables used
    outputs={"rsi_raw": rsi_value},
)
```

This example is a pattern, not proof that the source bot is already
instrumented. The Guardian adapter and redaction hardening are committed,
but `main.py` has **not** yet been patched at every calculation point.
Until those source hooks are added and a trace-coverage test passes, all
signals must be labelled `INCOMPLETE` for calculation audit purposes.


## Trace writer resilience and redaction

Trace events are written to the local structured log first. When the Guardian
audit database is configured, a bounded background worker attempts persistence
up to three times with short exponential delays; this retry never runs on the
trading signal thread. If all attempts fail, the event remains in the local
log and the writer failure counter is raised. Queue overflow is separately
counted as a dropped database-persistence event. Neither condition may be
reported as a successfully persisted audit event.

The serializer redacts credential-like fields, Telegram bot tokens, common
API-key query parameters, URL-embedded passwords and Bearer authorization
values. Redaction is defense in depth, not permission to log secrets: callers
must still omit credentials, raw authorization headers, private account data
and full provider URLs from trace payloads.
