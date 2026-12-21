# Payout-aware economics

```python
from guardian.economics import summarize_trade_economics

report = summarize_trade_economics(
    [
        {"result": "WIN", "stake": 100, "payout_rate": 0.80},
        {"result": "LOSS", "stake": 100, "payout_rate": 0.80},
    ],
    starting_equity=1000,
)
```

The calculator is deliberately pure: it has no broker, database, or live-trading
connection. Every trade must supply its verified result, stake and payout rate.
Optional fee and slippage assumptions are explicit per trade.

- WIN gross P&L = stake × payout rate.
- LOSS gross P&L = −stake.
- DRAW gross P&L = 0 before costs.
- Slippage cost = stake × slippage basis points / 10,000.
- Fee and slippage costs are charged on all outcomes.
- Expectancy is average net P&L per recorded trade.
- Profit factor is gross positive net-P&L divided by absolute negative net-P&L.
- Drawdown is calculated from the supplied starting equity and chronological
  input order, including costs.

This is an estimate under supplied payout and cost assumptions, not a broker
statement, guarantee, or live execution simulator. It must not be used as actual
performance reporting until stake, payout, fees, slippage and verified outcomes
are sourced from trusted records. Missing terms are rejected rather than guessed.

This module does not modify source-bot decisions, apply strategy changes, or
execute trades.


## Joining the virtual paper ledger safely

The pure `summarize_paper_observations()` helper can join ledger observations
to an explicit `terms_by_trace_id` mapping. Every mapping entry must provide
stake and payout rate; optional fee and slippage basis points must also be
explicit when non-zero. It sorts by timezone-aware `occurred_at`, excludes
observations whose result/price integrity is not `MATCH`, and reports missing
terms separately. If no eligible rows remain, it returns no monetary estimate.

Example input shape:

```python
terms_by_trace_id = {
    "trace-id-from-reviewed-ledger": {
        "stake": 10.0,
        "payout_rate": 0.82,
        "fee": 0.0,
        "slippage_bps": 0.0,
    }
}
```

This helper is intentionally not connected to Telegram `/paper` or the
database yet: the live source schema does not provide a trusted per-trade
stake/payout/cost record. A future integration must first add a versioned,
auditable source for those terms and confirm their currency and broker meaning.
