# Full Guardian Strategy Backtest

## What it does

`guardian.full_strategy_backtest.run_full_strategy_backtest` composes the
point-in-time Guardian pipeline (feature construction, historical evidence,
ML fit/prediction and final decision) with independently supplied forward
prices. It reports signal coverage, WIN/LOSS/DRAW counts, decisive win/loss
rates and, only when explicit economics terms exist for every signal, payout-
aware P&L, expectancy, profit factor and drawdown.

## Input contract

Each chronological case contains all fields required by
`replay_guardian_strategy`, plus:

- `case_id`: optional unique stable identifier.
- `outcome_time`: timezone-aware timestamp strictly after decision time.
- `entry_price`, `exit_price`: finite positive prices aligned to the intended
  evaluation horizon.
- Optional `stake` and `payout_rate`; optional `fee` and `slippage_bps`.

The market direction is computed independently from entry/exit prices. BUY
wins on UP, SELL wins on DOWN, and movements within the configured neutral
threshold are DRAW. NO_TRADE decisions count toward coverage but not trade
accuracy. DRAW is excluded from decisive win/loss rates.

## Safety and limitations

- Requires `approval_status="approved_for_testing"` and pinned version labels.
- No source bot import, DB writes, market API, Telegram, broker or live strategy
  modification.
- Future prices and historical/training snapshots are supplied by the caller;
  their provenance and source-bot parity must be validated separately.
- This is not an exact `main.py` runtime replay or broker expiry emulator.
- Monetary metrics are withheld unless every executed signal has explicit
  stake and payout terms. No payout, fees or slippage are invented.
- Passing tests does not establish profitability or authorize live release.

## Example

Call from an isolated test harness with a sanitized, timestamp-aligned dataset.
Do not run against production credentials or live broker endpoints.
