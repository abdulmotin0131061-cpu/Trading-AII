# Pure indicator primitives

`guardian/indicators.py` currently contains two isolated calculation helpers:

- `wilder_rsi_series`: mirrors the source's pandas EWM RSI configuration (`alpha=1/period`, `adjust=False`, `min_periods=period`) and its flat / zero-loss edge-case overrides.
- `simple_atr_series`: mirrors the source's true-range calculation and simple rolling ATR mean, including first-row high-low behavior.

These functions are for deterministic replay and focused parity work only. They are not imported by `main.py` and do not alter live trading. They reject missing/non-finite input instead of silently applying pandas NA behavior. The test vectors cover warm-up, rising/falling/flat prices, Wilder smoothing, true-range gaps and rolling windows. Full source equivalence still requires golden tests over real sanitized candle fixtures and branch-by-branch review.


The same module also includes the source's EMA5/EMA13 crossover and MACD formula chain (fast/slow EMA, MACD line, signal EMA and histogram), returning intermediate series and the existing source strength labels. These remain offline helpers, not live signal code.


The module now also includes `wilder_adx_components` (source Wilder directional-movement smoothing and minimum-history gate), `bollinger_series` (20-row population standard deviation and source decision rules), and `vwap_series` (typical-price volume weighting, with source-compatible invalid-volume-to-zero handling and negative-volume retention). These are still offline-only primitives; full equivalence requires fixture comparisons and no live routing has changed.


The test suite now compares RSI, ATR, EMA, MACD and Bollinger intermediate values against independent dependency-free reference calculations on a deterministic candle vector. This improves formula parity confidence but is not a test against live broker data or every production branch.


`calculate_indicator_snapshot()` composes RSI, ATR/TR, ADX/+DI/-DI, EMA crossover, MACD, Bollinger and VWAP into one aligned replay snapshot. It validates equal OHLCV lengths and marks the output as offline-only. This is a calculation aggregator, not the full source strategy and not a live integration.


## Historical Similarity and ML Replay

`guardian/strategy_replay.py` adds offline, deterministic formula replay for the source bot's named feature normalization, weighted feature distance, candidate eligibility/ranking, recency and similarity weights, weighted WIN/LOSS rate, Kish effective sample size, evidence classification, logistic-regression standardization and batch-gradient updates, and model inference contributions.

Historical candidates must be explicitly supplied with symbol, side, timeframe, timezone-aware start time, completed status, decisive WIN/LOSS result and stored feature vector. Records at or after the decision timestamp, pending results, wrong market keys, draws, malformed feature JSON and invalid feature vectors are excluded with reasons. The module does not query SQL or call the source bot. ML fitting reports in-sample accuracy only; it does not establish out-of-sample performance or probability calibration.

This is a mathematical replay primitive, not yet a full end-to-end strategy replay. The production SQL filter, exact source configuration/runtime values, source-generated setup features from full candle frames, live model cache/persistence and decision orchestration still need pinned fixture comparisons before claiming complete parity. No live trading path was changed.


`build_setup_features_from_snapshot()` now reconstructs the source bot's 15 named setup features from closed close/volume data plus an explicitly supplied source indicator snapshot, retaining raw values and intermediate calculations. ATR is intentionally consumed from the supplied indicator snapshot because close-only input cannot recreate high/low true range. This boundary is recorded in each result; complete OHLCV-to-feature parity still requires fixtures from the original indicator pipeline.


`train_ml_point_in_time()` adds the source model's per-symbol/side/timeframe isolation and strict `start_time < training_time` gate before fitting. It excludes pending, draw, future/equal-time, malformed-time and wrong-market rows with reasons. This prevents current/future outcome leakage at the supplied snapshot boundary; it does not prove the upstream database query or its indexes are correct.


## Pinned source parity: ADX, Bollinger and VWAP

`tests/test_indicator_golden_parity.py` adds test-only reference formulas pinned to
`main.py` snapshot `39d610b47604f93574171cc9d8224f8980417602`.
It compares the full Wilder ADX smoothing result (+DI/-DI included), the
population-standard-deviation Bollinger bands and their source decision rules,
and VWAP's typical-price weighting, invalid-volume-to-zero cleanup, retained
negative volumes, and non-positive-total gate. The live `main.py` is never
imported by the tests.

These tests establish parity only for the deterministic formula cases and
explicit edge cases. They do not establish identical pandas behavior for every
malformed input, full indicator-pipeline branch parity, market-data correctness,
or live profitability. All primitives remain offline-only and are not wired
into source-bot signal generation.
