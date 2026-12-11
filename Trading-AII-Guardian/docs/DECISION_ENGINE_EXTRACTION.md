# Pure final-decision extraction

`guardian.decision_engine` is a side-effect-free implementation of the final
weighted evidence aggregation and veto rule currently present in
`main.py::make_final_decision`. It has no imports from the live bot and no
database/API/Telegram/environment side effects. Its five policy parameters are
explicit in an immutable `DecisionConfig`.

The extraction preserves these source rules:
- indicator confidence is always the fallback layer;
- historical evidence contributes only for MODERATE or STRONG status with a
  non-null recent weighted win rate;
- ML contributes only with status AVAILABLE and a non-null probability;
- available layers are renormalized by their available configured weights;
- STRONG historical evidence below the configured threshold vetoes a trade;
- confidence below the configured minimum returns NO_TRADE.

## Important distinction

This is an isolated, manually transcribed pure implementation with focused
golden-case tests. It is not yet mechanically proven equivalent to the source
function for every possible input. The live bot does not import this module,
so no production behavior changes. Before using it as the baseline evaluator
in a full candle replay, add a parity harness that extracts/executes the source
function in a tightly controlled AST sandbox or compare a comprehensive corpus
of captured source decisions and layer inputs.

## Full replay still requires more extraction

The source strategy's indicator pipeline, historical evidence query and ML
model lifecycle depend on global configuration, DB state, learned market
weights and model records. Those dependencies must be exported as immutable,
versioned replay inputs and their pure calculations extracted separately.
Until then, this module validates only the final decision aggregation layer;
it does not claim to recreate the complete live strategy.
