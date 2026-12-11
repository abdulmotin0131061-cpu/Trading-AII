# Paired Shadow Comparison

The `guardian.shadow` module evaluates a **paired decision stream**. Each
case must contain a stable `case_id`, the existing bot's baseline decision,
a separately generated candidate decision, and the realized WIN/LOSS/DRAW
outcome. Both decisions must correspond to the same point-in-time market input.

Example (inside the Guardian package directory):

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
invalid labels, and an expected dataset hash mismatch. Its SHA-256 fingerprint
is deterministic and independent of input row ordering. Results distinguish
directional accuracy from signal coverage so a candidate cannot appear better
merely by emitting fewer signals without that fact being visible.

## Important current boundary

This is the comparison/evaluation layer, **not yet a full strategy replay
adapter**. It does not import `main.py` (which has live database/API startup
side effects), execute proposal code, fetch candles, or generate candidate
signals. A separate isolated replay adapter still needs to reconstruct the
bot's exact point-in-time inputs and decision logic from version-pinned source
and historical candle data. Until that adapter is implemented and independently
tested, this module can compare supplied paired outputs only; it must not be
described as proof that an alternative strategy beats the live bot.

No broker or exchange order endpoint is called. No source-bot database is
written. A completed comparison is evidence for human review only, never
permission to release a proposal to live trading.
