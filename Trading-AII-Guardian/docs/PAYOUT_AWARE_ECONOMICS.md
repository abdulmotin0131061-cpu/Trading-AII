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
