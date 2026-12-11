# End-to-end Guardian pipeline replay

`guardian.strategy_pipeline_replay.replay_guardian_strategy` composes the
existing pure primitives into a deterministic, approval-gated, point-in-time
Guardian pipeline for caller-supplied snapshots.

## Per-case stages

1. Rebuild the 15 normalized setup features from closed OHLCV candles and a
   supplied indicator snapshot; retain raw features and intermediate values.
2. Replay historical similarity with exact symbol/side/timeframe filters,
   completed WIN/LOSS only, strict-before-decision cutoff, distance threshold,
   top-N ranking, recency/similarity weighting and effective sample size.
3. Refit the ML model using only completed decisive rows for the same market
   key strictly before the decision time; retain training iteration evidence.
4. Predict using the fitted model and expose contributions, dot product, bias,
   logit and sigmoid output.
5. Apply the pure final decision layer and retain its components and veto.

The result includes a stable SHA-256 fingerprint and explicit safety flags.
A proposal must have `approval_status="approved_for_testing"`; this approval
permits isolated offline evaluation only.

## Input contract

Each case supplies `decision_time`, `symbol`, `side`, `timeframe`,
`close`, `indicator_snapshot`, `historical_candidates`, and
`training_rows`. Optional OHLCV high/low/volume are used by the feature
builder. Candidate and training rows must be sanitized snapshots, not mutable
database cursors. Each row must contain market key, timezone-aware
`start_time`, completed status/result and stored `setup_features`.

## Important limitations

This is an end-to-end composition of Guardian-side primitives, not yet a
source-vs-Guardian equivalence replay. It does not import or execute `main.py`,
run the source SQL query, reconstruct every original indicator from candles,
reuse the source model cache, or reproduce retraining cooldown/persistence.
The caller-provided indicator snapshot must be independently validated.
No outcome settlement, payout ledger, baseline-vs-candidate metrics, live API,
Telegram, broker or live strategy change is performed.

A successful result means the supplied snapshot was processed reproducibly;
it does not prove source parity, strategy profitability or deployment safety.
