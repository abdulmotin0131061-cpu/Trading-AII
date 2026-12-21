# Point-in-time Candle Replay Adapter

`guardian.replay` supplies a deterministic paired replay boundary for two
reviewed, pure decision evaluators. It validates timestamped OHLCV rows,
requires explicit proposal approval, pins evaluator version labels, fingerprints
the canonical dataset and paired decisions, and presents both evaluators with
the exact same historical prefix for each decision.

At replay index `i`, evaluators receive only `candles[:i]`. The next candle's
timestamp is provided for alignment, but its OHLCV values are withheld. Both
evaluators therefore make a decision from the same prior closed-candle history.
Timestamps must be timezone-aware, unique and strictly increasing; OHLCV values
must be finite and internally consistent.

## Example

```python
from guardian.replay import replay_paired_decisions

report = replay_paired_decisions(
    candles,
    baseline_evaluator=reviewed_baseline,
    candidate_evaluator=reviewed_candidate,
    baseline_version="<immutable-baseline-version>",
    candidate_version="<immutable-candidate-version>",
    proposal_id="guardian-proposal-...",
    approval_status="approved_for_testing",
    symbol="EUR/USD",
    timeframe="1m",
    warmup_candles=50,
)
```

## Security boundary

This adapter does not import `main.py`, load environment credentials, open a
database connection, call a market API, write to the source database, send a
broker order, or execute proposal source text. It accepts already-loaded candle
records and caller-supplied evaluators.

**It is not an OS/container sandbox.** Evaluator callables run in the current
Python process. Only reviewed, deterministic, side-effect-free evaluator
functions may be passed. Never load a proposal's generated Python module here.
Running untrusted candidate code requires a separately provisioned isolated
container/process with no credentials, no network, read-only input mounts,
resource limits and a disposable filesystem.

## What remains before a genuine strategy comparison

The current source bot starts with environment/database side effects at module
import and its complete decision pipeline depends on database history, ML state,
indicator weights and market-data preparation. This adapter intentionally does
not import that module. A separate reviewed extraction of the pure decision
functions and a version-pinned historical state/candle exporter are still
required before this can claim to reproduce the existing bot's actual strategy.
Likewise, outcome joining, spread/fees/slippage, payout model, confidence
intervals and net-P&L/drawdown calculations must be added before profitability
comparisons. No live or paper orders are placed by this adapter.
