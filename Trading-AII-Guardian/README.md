# Trading-AII Guardian

Independent, human-controlled auditor for the Trading-AII signal bot.

> **Safety boundary:** Guardian is read-only against the live Trading-AII database and has no live trading or deployment credentials. It never edits or deploys the live bot. Improvements are developed in an isolated branch/environment and require explicit human approval before any deployment.

## Development status

**Phase 1 foundation:** event/trace contract, configuration, audit schema, local event recorder.

**Phase 2 added:** PostgreSQL persistence in the Guardian-owned database, deduplicated issue tracking with acknowledgement/resolution states, and a basic self-health check. Trace events continue to be written to the local structured log if the Guardian database is unavailable.\n\n**Phase 3 integration added on the feature branch:** `main.py` now reads credentials from environment variables and emits correlated trace events for each indicator output, weighted-vote contributions/gates, historical evidence, ML output, final decision, signal persistence, and Twelve Data outcome comparison. The events explicitly mark indicator internals as partial: intermediate arrays/variables inside every indicator formula are not yet all captured. The Guardian bridge uses a dedicated audit database when `GUARDIAN_DATABASE_URL` is configured.\n\n**Phase 4 services added:** deduplicated Telegram issue alerts (six-hour cooldown), evidence-based diagnostics, Dhaka-time daily reports including verified outcomes, and a standalone Docker worker. The diagnostics are conservative rule-based checks, not an LLM root-cause engine. Deployment and external credentials remain user-configured; no service has been deployed.

This is still a development scaffold, not a production 24/7 service. It has not yet been connected to every live Trading-AII calculation, and no claim of complete calculation coverage is made.

## The one-by-one calculation audit requirement

Guardian can inspect every calculation only if Trading-AII emits a structured trace at each relevant execution point. The intended trace chain is:

1. Market-data request: provider, symbol, interval, request time, response time, status, candle timestamps, raw-data hash and validation outcome. Do not store API secrets.
2. Data preparation: input row count, selected candle timestamps, missing-value handling, sorting, resampling and normalized input values (or a privacy-safe payload reference).
3. Every indicator: exact function/version, parameters, input values or immutable input reference, intermediate values, output value, rounding, and errors.
4. Every vote/feature: indicator output, BUY/SELL/NEUTRAL mapping, weight, adjusted weight, contribution to each side and reason.
5. Every filter: threshold, observed value, pass/fail, and reason.
6. Decision aggregation: all component scores, formula/version, denominator, final score, confidence definition, conflicts, gates and final decision.
7. Signal construction: symbol, side, signal timestamp, intended entry/expiry, price source, code version and trace ID.
8. Outcome verification: source, entry/exit observations, expiry, payout assumptions, result status and any mismatch with the broker/platform.

A trace event must be emitted **inside or immediately around the function that performs the calculation**. A monitor watching only Telegram messages or database trade rows cannot reconstruct hidden intermediate calculations accurately.

## Repository layout

- `guardian/`: configuration, event contract, local trace recorder, source-bot bridge, audit storage and SQL schema.
- `docs/`: integration contract and source-bot environment template.\n- `guardian/runner.py`: separate alert/report worker.\n- `DEPLOYMENT.md`: manual worker deployment steps.

## Run the Guardian worker locally

From the repository root:

```bash
cd Trading-AII-Guardian
python -m venv .venv
# Activate .venv, then:
pip install -r requirements.txt
cp .env.example .env
python -m guardian.init_db
python -m guardian.smoke_test
python -m guardian.runner
```

Configure a dedicated Guardian audit database before `init_db`. To configure the
source Trading-AII bot, copy the variable names from
`docs/TRADING_AII_ENV.example` into a separate root-level `.env`; never commit
that file. The source bot runs from the repository root with `python main.py`.

Do not point Guardian at a production database with write privileges. Use a separate audit database. The live bot connection, if later added, must be read-only.

## Next phases

1. Add safe, read-only connection to Trading-AII and instrument the actual bot code.
2. Add system health, API/data quality and event completeness checks.
3. Add performance analysis and statistically cautious issue detection.
4. Add persistent issue lifecycle, deduplicated Telegram alerts and Dhaka midnight reports.
5. Add local/cloud reasoning with evidence-bound outputs.
6. Add isolated patch generation, tests, walk-forward backtests, shadow and paper trading.
7. Add approval-gated deployment and rollback proposal workflow.

No profitability or signal accuracy is claimed by this project.
