# Independent market truth labels

Use `guardian.market_truth.classify_market_direction` to create an UP/DOWN/FLAT
label from independently timestamp-aligned entry and exit prices. This avoids
reusing the original bot's WIN/LOSS label, which is relative to the baseline
trade and would bias a candidate strategy's accuracy.

The optional neutral threshold is measured in basis points. Movements whose
absolute return is less than or equal to that threshold are FLAT. Both prices
must be positive and all inputs finite.

This helper does not fetch or align prices. The caller must ensure both prices
come from the same trusted instrument/feed and correspond exactly to the
strategy's entry and expiry timestamps. If data alignment is uncertain, do not
produce an accuracy label. This is directional classification only, not
payout-aware P&L or profitability.
