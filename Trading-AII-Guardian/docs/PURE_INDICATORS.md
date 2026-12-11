# Pure indicator primitives

`guardian/indicators.py` currently contains two isolated calculation helpers:

- `wilder_rsi_series`: mirrors the source's pandas EWM RSI configuration (`alpha=1/period`, `adjust=False`, `min_periods=period`) and its flat / zero-loss edge-case overrides.
- `simple_atr_series`: mirrors the source's true-range calculation and simple rolling ATR mean, including first-row high-low behavior.

These functions are for deterministic replay and focused parity work only. They are not imported by `main.py` and do not alter live trading. They reject missing/non-finite input instead of silently applying pandas NA behavior. The test vectors cover warm-up, rising/falling/flat prices, Wilder smoothing, true-range gaps and rolling windows. Full source equivalence still requires golden tests over real sanitized candle fixtures and branch-by-branch review.


The same module also includes the source's EMA5/EMA13 crossover and MACD formula chain (fast/slow EMA, MACD line, signal EMA and histogram), returning intermediate series and the existing source strength labels. These remain offline helpers, not live signal code.


The module now also includes `wilder_adx_components` (source Wilder directional-movement smoothing and minimum-history gate), `bollinger_series` (20-row population standard deviation and source decision rules), and `vwap_series` (typical-price volume weighting, with source-compatible invalid-volume-to-zero handling and negative-volume retention). These are still offline-only primitives; full equivalence requires fixture comparisons and no live routing has changed.


The test suite now compares RSI, ATR, EMA, MACD and Bollinger intermediate values against independent dependency-free reference calculations on a deterministic candle vector. This improves formula parity confidence but is not a test against live broker data or every production branch.


`calculate_indicator_snapshot()` composes RSI, ATR/TR, ADX/+DI/-DI, EMA crossover, MACD, Bollinger and VWAP into one aligned replay snapshot. It validates equal OHLCV lengths and marks the output as offline-only. This is a calculation aggregator, not the full source strategy and not a live integration.
