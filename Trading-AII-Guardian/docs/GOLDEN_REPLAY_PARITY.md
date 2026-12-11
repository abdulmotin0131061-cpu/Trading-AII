# Golden replay parity boundary

## Pinned source

The test-only source reference is pinned to `main.py` blob/source snapshot at
`39d610b47604f93574171cc9d8224f8980417602` on `guardian-foundation`.
The tests deliberately do not import `main.py`: importing it initializes
environment configuration, database pools and runtime services.

## Covered deterministic formula checks

`tests/test_source_golden_parity.py` compares the Guardian's pure replay
implementation against test-only copies of the source formulas for:

- Weighted absolute feature distance, recency half-life weighting, similarity
  multiplier, weighted win rate and Kish effective sample size.
- Standardized batch-gradient logistic regression, L2 term, parameter
  updates, unscaling of coefficients and in-sample training accuracy.
- Raw-feature dot product and clipped logistic sigmoid prediction.
- Final decision layer eligibility, available-weight renormalization,
  minimum-confidence gate and strong-history veto.

The test suite also separately checks feature normalization clamps and setup
feature intermediate calculations. These checks are deterministic formula
comparisons; they are not a complete production replay.

## Explicitly not proven

- The SQL candidate query, PostgreSQL ordering/limit, row serialization,
  source ML model cache, retraining cooldown and persistence lifecycle.
- Exact equivalence of every indicator's source DataFrame calculation and
  every branch/early return in the full indicator pipeline.
- End-to-end orchestration from market-data response through all indicators,
  historical SQL, ML model retrieval/training, final decision and signal
  persistence.
- Identical runtime configuration: environment overrides must be pinned and
  passed explicitly before a real replay can claim production parity.
- Live API/provider behavior, broker settlement, profitability or future
  performance.

A parity test passing means only that the specific deterministic formula and
fixture matched within its asserted numeric tolerance. It does not establish
that the entire live bot and Guardian are equivalent. A full end-to-end golden
replay still requires a sanitized, immutable candle/history fixture, pinned
runtime configuration, source-side expected trace, and a replay orchestrator
that records every stage and compares outputs without importing or executing
the live bot.


## Additional indicator formula parity

tests/test_indicator_golden_parity.py now pins the same source snapshot and
compares independent test-only reference calculations for:

- Wilder ADX: true range, directional movement, Wilder-smoothed TR/+DM/-DM,
  DX sequence, initial ADX mean and subsequent smoothing, including the
  source minimum-history and zero-directional-total behavior.
- Bollinger: rolling mean, population standard deviation (ddof=0), band
  bounds, normalized position, epsilon width and all four source decision
  branches.
- VWAP: typical-price weighting, source volume coercion (invalid -> 0),
  retention of negative volume values, relative distance, strength and the
  non-positive-total unavailable gate.

The parity tests compare deterministic formula fixtures and do not import
main.py. They do not certify every malformed DataFrame/pandas edge case,
full indicator orchestration, live trace delivery or broker-side market truth.
