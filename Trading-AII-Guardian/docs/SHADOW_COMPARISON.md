# Paired Shadow Comparison

The `guardian.shadow` module compares paired decisions against an **independent
market-direction label**, not the source bot's WIN/LOSS trade result. Each case
must contain a stable `case_id`, baseline and candidate decisions, and
`market_direction` equal to UP, DOWN or FLAT. Both decisions must use the same
point-in-time input. Directional accuracy is calculated only for UP/DOWN
samples; FLAT is reported separately. NO_TRADE reduces signal coverage and is
not counted as a directional prediction.

This distinction is essential: a WIN/LOSS label belongs to the original
baseline trade and cannot be reused as ground truth for a candidate strategy.
Doing so would bias candidate evaluation. If independent market direction
cannot be established from timestamp-aligned entry/expiry prices, the
comparison must not claim candidate accuracy.

```python
from guardian.shadow import compare_shadow_decisions

report = compare_shadow_decisions(
    replay_cases,
    proposal_id="guardian-proposal-...",
    approval_status="approved_for_testing",
    source_commit="<exact-baseline-git-commit>",
    min_cases=20,
)
```

The evaluator refuses unapproved proposals, duplicate/missing case IDs,
invalid decision/direction labels, and an expected dataset hash mismatch.
Its SHA-256 fingerprint is deterministic and independent of input row order.

## Important current boundary

This is a comparison/evaluation layer, not a full strategy replay adapter. It
does not import `main.py`, execute proposal code, fetch candles, or generate
candidate signals. The candle replay adapter currently accepts reviewed pure
evaluator callables, but the source bot's full indicator, historical-evidence,
and ML state pipeline has not yet been extracted. Until that work is complete,
this module compares supplied paired outputs only; it must not be described as
proof that an alternative strategy beats the live bot.

No broker endpoint is called. No source-bot database is written. A completed
comparison is evidence for human review only, never permission to release a
proposal to live trading.
