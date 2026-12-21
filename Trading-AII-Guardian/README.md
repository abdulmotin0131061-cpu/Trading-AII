# Trading-AII Guardian

Independent, human-controlled auditor for the Trading-AII signal bot.

> **Safety boundary:** Guardian observes the signal bot. It does not place trades,
> change live strategy parameters, write to the Trading-AII trading database, or
> deploy code. Any proposed improvement must be tested separately and approved
> by a human before use.

## Current development status

The Guardian implementation is developed on the `guardian-foundation` branch and draft PR #2 is not merged. The default `main` branch contains no Guardian implementation changes. A temporary accidental add/delete commit pair for `watchdog.py` was reverted on `main`; the file is absent there, but those two commits remain in its history.

Implemented on the feature branch:

- Environment-based source-bot credentials; no new credentials are hard-coded.
- A separate Guardian-owned PostgreSQL audit schema.
- A low-dependency bridge that emits correlated trace events from the source bot.
- Local structured logs plus a bounded background database-writer queue.
- Redaction of common secret fields and API query credentials.
- Issue fingerprinting, persistent issue status, and notification cooldowns.\n- Append-only Guardian audit memory with idempotent issue-occurrence history, exact-fingerprint recurrence lookup, allow-listed metadata, and private Telegram `/memory guardian-<24hex>` inspection. Historical similarity is context only, never proof of a repeated root cause.
- Optional Telegram issue alerts and Asia/Dhaka daily reports, persisted in Guardian PostgreSQL.
- Private Telegram issue/proposal/mode controls: /issues, /memory, /ack, /ignore, /fixed (user-reported only), /reopen, /proposals, /approve-test, /reject-proposal, /mode, /health, /brain, /purpose and /validate; only the configured chat can issue commands.
- Three persistent operating modes: Observer (default, monitoring and alerts only), Investigator (evidence-linked analysis), and Improvement (investigation plus saved proposals). No mode can change live code, strategy or execute trades.
- Evidence-linked root-cause hypotheses and persisted improvement proposals with explicit test plans; prior issue history and proposal decisions are fed into new investigations as non-causal context. Read-only validation results are stored with market/sample metadata; user approval only authorizes isolated testing, not live release.
- Acknowledged/ignored non-critical issues are suppressed; critical issues may be escalated again with an explanation.
- Read-only GitHub tree/hash monitoring detects added, changed and deleted files, stores snapshots, and reports changes without modifying or deploying code; selected Python files also receive AST function-body hash comparison.
- Purpose/dependency inventory preserves qualified class/nested function names, module/function docstring summaries, uniquely resolved static call edges, ambiguous references and a persisted 24-hour runtime-observation window (heuristic, not semantic proof).
- Periodic health checks cover Guardian DB, asynchronous trace-writer queue/persistence health, market-data freshness/errors, optional transaction-level read-only source DB access, disk, CPU load, available system memory, database/system clock skew and TCP reachability to market-data/Telegram APIs.
- An independent watchdog process checks persistent worker heartbeats and sends outage/recovery alerts; it must run as a separate service to detect worker death.
- Verified outcome performance analysis: WIN/LOSS/DRAW, win/loss rates, streaks, and asset/direction/timeframe/ATR-volatility/signal-score/ML-status/evidence-status buckets when source events include those fields. The indicator score is not a calibrated probability.
- Conservative evidence-based checks for repeated errors, incomplete traces,
  and a low recent verified win rate (only after a minimum sample).
- Hybrid local-first diagnostics: optional Ollama model support, with cloud fallback separately opt-in; both are disabled by default. Provider circuit breakers pause repeated failing calls, request timeouts are bounded, evidence text is allow-listed/sanitized, likely credential strings are redacted, and model output is length-limited. Model output remains hypotheses only; it cannot authorize a live change.
- Docker worker, deployment notes, unit tests, and GitHub Actions checks.

**Not deployed:** no Railway service, Guardian database, or Guardian Telegram bot
has been provisioned. The draft PR is not merged.

## Calculation audit: honest coverage statement

The source bot currently emits explicit trace events for market-data HTTP
responses/retry attempts, per-symbol batch extraction, candle preparation,
indicator outputs, weighted vote/decision evidence, historical evidence, ML
prediction/training summaries, final decisions, signal persistence, outcome
verification, and indicator-weight updates. The ADX audit includes initial
Wilder smoothing sums, iterative smoothing, and zero-denominator branch counts. A bounded function-boundary
decorator also records inputs/outputs for selected data, candle, indicator,
historical, ML and decision functions. Nested decorated calls share the active
signal trace ID where one is available. Large frames/arrays are represented by
row/element counts and SHA-256 fingerprints, not silently truncated raw values.

This is **not yet a complete one-by-one calculation audit**. The boundary
decorator captures function inputs and returned outputs, not every internal
assignment. Selected intermediate values for indicators, historical candidate distance/ranking/weights, and ML training/prediction are emitted in bounded formula-step events. However, every RSI/ADX/ATR/EMA/MACD/Bollinger/VWAP formula, every feature-normalization operation, all early-return/filter paths, and all runtime branches are not yet fully emitted as separate trace events.
Where known, the source marks the evidence `INCOMPLETE`; it must not be
interpreted as a fully audited calculation.

Run the static coverage inventory from this folder:

```bash
python -m guardian.source_audit ../main.py
python -m guardian.source_audit ../main.py --json
```

The inventory intentionally distinguishes `BOUNDARY_ONLY` from
`NOT_INSTRUMENTED`. It never treats a caller's final output event as proof
that the called function's internal formula was captured. It is a source
inventory, not proof of runtime delivery.

## Intended trace chain

1. Market-data request and response, provider status, symbol, timeframe,
   timestamps, row counts, and a data fingerprint.
2. Candle ordering, closed-candle selection, validation and normalization.
3. Every indicator's formula inputs, parameters, intermediate arrays/values,
   output, rounding and error path.
4. Every indicator vote, weight, adjusted contribution and reason.
5. Every filter's threshold, observed value, pass/fail and reason.
6. Historical candidate query, each candidate distance, ranking, selection,
   recency/similarity weights and aggregate statistics.
7. ML training data selection, feature matrix, logits, gradients, parameter
   updates, validation metrics and prediction.
8. Final aggregation formula, weights, denominator, confidence definition,
   gates, conflicts and final decision.
9. Signal construction, persistence and notification.
10. Outcome source, entry/exit observations, expiry, comparison and mismatch.

A trace event must be emitted inside or immediately around the function that
performs the calculation. A Telegram message or saved trade row cannot recreate
hidden intermediate calculations after the fact.

## Repository layout

- `guardian/`: configuration, event contract, trace bridge, audit storage,
  issue analysis, notifications, reporting and worker.
- `guardian/source_audit.py`: static calculation coverage inventory.
- `guardian/performance.py`: outcome metrics with explicit unavailable monetary fields.
- `guardian/code_monitor.py`: read-only GitHub source change detection.
- `guardian/issue_commands.py`: private Telegram issue acknowledgement and feedback commands.
- `guardian/purpose_map.py`: static module-purpose and dependency inventory.
- `guardian/health.py`: Guardian, market-data, optional source DB and resource health checks.
- `guardian/watchdog.py`: independent process for detecting stale/missing worker heartbeats.
- `guardian/llm_analysis.py`: local-first Ollama diagnostics and separately gated OpenAI fallback.
- `guardian/root_cause.py`: trace-linked, evidence-only root-cause hypotheses.
- `guardian/improvement_advisor.py`: evidence-gated improvement proposal plans; no automatic patch or live edit.
- `guardian/backtest.py`: isolated chronological expanding-window ML walk-forward evaluator.
- `guardian/full_strategy_backtest.py`: approval-gated chronological end-to-end Guardian pipeline backtest with independently supplied forward prices, coverage and outcome metrics; optional payout-aware economics require explicit terms for every signal. Offline only; not exact original `main.py` or broker settlement parity.
- `guardian/paper.py`: read-only virtual outcome ledger; pairs final decision traces with committed Twelve Data outcome traces, computes gross directional price movement and flags source-result/price mismatches. It never sends orders.
- `docs/`: trace contract and source-bot environment template.
- `DEPLOYMENT.md`: generic worker deployment requirements.
- `RAILWAY.md`: prepared Railway deployment plan; it does not deploy anything.

## Local development

From the repository root:

```bash
cd Trading-AII-Guardian
python -m venv .venv
# Activate .venv, then:
pip install -r requirements.txt
cp .env.example .env
python -m guardian.init_db
python -m guardian.smoke_test
python -m guardian.source_audit ../main.py
python -m guardian.purpose_map ../main.py
python -m guardian.backtest --symbol EUR/USD --side BUY --timeframe 1m
python -m guardian.runner
```

Configure a dedicated Guardian database before running `init_db`. For optional GitHub code-change alerts, set `TRADING_AII_GITHUB_REPO=owner/repository`, `TRADING_AII_GITHUB_REF=main`, `TRADING_AII_GITHUB_PYTHON_PATHS=main.py`, and optionally `TRADING_AII_GITHUB_TOKEN`; the first successful poll is a baseline and later blob-SHA changes are reported. For Telegram commands, use the Guardian bot and send commands from the configured `GUARDIAN_TELEGRAM_CHAT_ID`: `/help`, `/issues`, `/ack guardian-<id>`, `/ignore guardian-<id>`, `/fixed guardian-<id>`, or `/reopen guardian-<id>`. The `/fixed` command records your report but does not mark an issue independently verified. The source
Trading-AII bot uses its own root-level `.env` based on
`docs/TRADING_AII_ENV.example`. Never commit either `.env` file.

## Automated Guardian tests

From `Trading-AII-Guardian`, run:

```bash
python -m compileall -q guardian
PYTHONPATH=. python -m unittest discover -s tests -v
```

The dedicated GitHub Actions workflow runs module compilation and the unit
suite on relevant Guardian changes and pull requests. It does not require
production credentials or a live Guardian database. Unit-test success is not
a substitute for PostgreSQL integration tests or a deployed runtime check.

## Safety and release blockers

- Rotate every credential that was previously exposed in source code. This
  includes data-provider keys, Telegram bot credentials and database passwords.
  Rotation must be done by the account owner; this repository cannot do it.
- Old secrets may remain in Git history even after source files are cleaned.
  History rewriting requires a separate reviewed operation.
- Do not merge the draft PR or deploy until credential rotation and environment
  configuration are complete.
- Set `GUARDIAN_DATABASE_URL` to a dedicated Guardian database, never the
  Trading-AII production database.
- Use a separate Telegram bot for Guardian alerts.
- Optional LLM diagnosis is off by default. Enabling it sends a compact,
  redacted issue summary to the configured API and may incur charges.
- CI checks and unit tests do not prove live API correctness, runtime trace
  completeness, database connectivity, Telegram delivery or profitability.

## Remaining engineering work before production use

1. Instrument every indicator formula's intermediate arrays and scalar steps.
2. Instrument candle validation, data preparation and all early-return gates.
3. Instrument historical SQL candidates, similarity distances, ranking and
   recency-weighted calculations without dumping unbounded history.
4. Finish ML formula/trace coverage. A chronological expanding-window
   walk-forward evaluator now exists for stored ML features/outcomes; validate
   its source DB data and add a full candle/strategy backtest separately.
5. Extend trace coverage from selected formula summaries to every required
   intermediate assignment, array transformation, branch and early return.
6. Add database retention/backup policy and live alert-delivery integration tests.
7. Automatic isolated patch generation/execution, shadow comparison and
   paper-trading orchestration remain future work; saved proposals are plans only.
8. Only after human review, configure the hosting service and deploy the worker.

No signal accuracy or profitability is claimed.


## New work in progress

- Performance analytics now calculate verified WIN/LOSS/DRAW counts, rates, streaks, and breakdowns by asset/direction/timeframe/ADX-SMA regime/ATR volatility state/directional score band/ML status/historical evidence status when those fields are present.
- Guardian refreshes the configured source purpose/dependency inventory every six hours, joins function names to the previous 24 hours of runtime trace operations, persists each source-version inventory, and includes coverage counts in the daily report. "Not seen" means not observed in that window, not defective. Monetary expectancy, profit factor and drawdown are intentionally marked unavailable unless net P&L is recorded for every outcome; no payout assumptions are fabricated.
- GitHub source change monitoring polls the configured public/private repository ref, compares complete Git blob manifests, stores a baseline and reports added/modified/deleted paths. It is read-only and never deploys or edits code.
  Function-level hashes are computed only for the comma-separated paths in `TRADING_AII_GITHUB_PYTHON_PATHS` (default `main.py`); other files receive Git blob-level comparison only. The first successful poll is a baseline, so it does not report pre-existing changes. If a configured Python file cannot be fetched or parsed, the poll fails without advancing the stored snapshot. This monitor compares source snapshots; it does not prove that a running bot process has loaded that commit.
- Private Telegram commands support acknowledgement, ignore, user-reported-fixed and reopen states. A user-reported fix is not called resolved until independently verified.
- Purpose/dependency inventory, local-first/cloud-fallback diagnostics, walk-forward ML evaluation, expanded health checks and a separately runnable watchdog have since been added. The current inventory contains 80 functions and 209 uniquely resolved dependency edges; qualified nested/class names are retained.
- Outcome traces now carry timeframe, ADX/SMA market regime, ATR volatility state, indicator score, ML status and historical evidence status. The ADX/SMA regime labels are TRENDING_BULLISH, TRENDING_BEARISH, TRENDING_UNALIGNED, RANGING_OR_WEAK_TREND, TRANSITIONAL or UNKNOWN; ATR volatility remains a separate field. Reports can segment by asset, direction, timeframe, volatility state, signal-score band, ML status and historical-evidence status.
- The signal score is explicitly not treated as a calibrated probability. The current bot does not record a named strategy ID or actual per-trade net P&L/stake/payout, so strategy leaders and true monetary metrics remain unavailable rather than fabricated.
- Still outstanding: complete every intermediate calculation trace; real runtime integration verification; full candle/strategy backtesting; shadow/paper trading; automated patch/test runner; approval-gated rollback executor; database retention/backup; robust change-to-issue verification; and production integration tests.

## Offline walk-forward validation

The ML validation harness reads completed feature/outcome rows through
TRADING_AII_READONLY_DATABASE_URL and explicitly starts a read-only transaction.
It trains only on earlier rows, fits feature scaling on the training portion,
then evaluates later rows in chronological folds. It does not write to the
source database or modify the live model.

Example:

```bash
python -m guardian.backtest --symbol EUR/USD --side BUY --timeframe 1m --limit 5000
```

Set GUARDIAN_DATABASE_URL as well if the validation report should be saved to
guardian_validation_runs. This is ML feature/outcome walk-forward validation,
not a full strategy/candle backtest and not proof of future profitability.


## Improvement proposals and approvals

Important evidence-backed findings may create a saved draft proposal. Use /proposals
in the configured private Telegram chat to review it. /approve-test <proposal-id>
records approval to begin isolated testing only; it does not authorize editing the
live bot, changing live strategy, merging, or deploying. /reject-proposal records a
rejection. Proposal history is stored in Guardian PostgreSQL. Automatic code-patch
generation and test execution are not yet implemented.


## Independent watchdog

The Guardian worker writes a UTC heartbeat to its own database. To monitor worker
death, run a second process/container with `python -m guardian.watchdog`. Configure
`GUARDIAN_WATCHDOG_POLL_SECONDS` and `GUARDIAN_WATCHDOG_STALE_SECONDS`. The
watchdog alerts once per outage and on recovery. It cannot alert on Guardian DB
failure using the same DB, so an external uptime monitor is still recommended.


## Expanded system health signals

Health checks compare the host clock against PostgreSQL time, inspect CPU load,
system memory availability, disk free space and process peak RSS, and perform
short TCP reachability probes to the configured market-data provider and (when
configured) Telegram API. These checks do not prove provider authentication,
API correctness, or successful Telegram message delivery. Configure
`GUARDIAN_MARKET_DATA_HOST` when using a provider host other than Twelve Data.


## Hybrid local/cloud diagnostic brain

Set `GUARDIAN_LOCAL_LLM_ENABLED=true` and configure
`GUARDIAN_LOCAL_LLM_MODEL` to use a locally hosted Ollama model first. The
local endpoint defaults to `http://127.0.0.1:11434/api/generate`. If local
inference is unavailable, Guardian does **not** send evidence to a cloud model
unless both `GUARDIAN_LLM_ANALYSIS_ENABLED=true` and
`GUARDIAN_LLM_CLOUD_FALLBACK_ENABLED=true` are explicitly set. Both local and
cloud modes are disabled by default. Only allow-listed diagnostic facts are
sent; raw candles, source code, tokens and database URLs are excluded. Local
model quality and availability depend on the host's installed model and
resources.


## Operating modes

The default is `observer`: Guardian continuously monitors and sends evidence-backed
alerts but does not run deeper investigation or create improvement proposals.
In the configured private Telegram chat:

- `/mode` shows the current mode and descriptions.
- `/mode observer` keeps monitoring and alerts only.
- `/mode investigator` enables linked trace investigation and optional LLM hypotheses.
- `/mode improvement` also saves evidence-gated improvement proposals.

Mode choice is persisted in Guardian PostgreSQL. It never authorizes live code
edits, strategy changes, trade execution, merge or deployment. The automated
patch/test runner is still not implemented.


## Read-only paper outcome ledger

The worker pairs a source-bot `decision.final` trace with its matching
`outcome.verification` trace only after the source outcome transaction has
committed. It stores one idempotent virtual observation per trace ID in
`guardian_paper_observations`. The ledger computes gross directional price
movement from observed entry/exit prices and checks that the recorded WIN/LOSS/DRAW
agrees with the price comparison. A mismatch is retained and counted as an
integrity warning, not silently corrected.

Use `/paper` or `/paper 14` in the configured private Telegram chat for a
30-day or 14-day summary. This is a read-only paper outcome ledger, not a broker
paper-trading account and not an independent strategy backtest: no orders,
capital, spread, fees, slippage or platform settlement are simulated. It only
records source signals with correlated, committed outcomes. Twelve Data expiry
open comparisons can differ from Quotex or another broker/platform outcome.
A new Guardian database needs the updated `guardian/schema.sql` initialized
before the ledger can store rows.

## Performance evidence fields

Verified outcome events now include the source bot timeframe, ATR volatility state,
indicator directional score, ML status and historical-evidence status. Daily
analytics segment results across those fields as well as asset and direction.
The score bands are descriptive only: the source bot's indicator confidence is
not a calibrated win probability. No named strategy identifier or monetary
stake/payout/net-P&L is currently recorded by the source bot, so Guardian marks
those strategy/monetary comparisons unavailable instead of inventing them.


## Approval-gated proposal validation sandbox

The `/run-validation` command now requires the proposal status
`approved_for_testing` and routes through `guardian/sandbox.py`. The sandbox
fails closed unless `TRADING_AII_GITHUB_REPO` and
`TRADING_AII_GITHUB_REF` identify a GitHub source ref that can be resolved to
an immutable commit. It records the commit SHA, `main.py` Git blob SHA, exact
Guardian evaluator SHA-256, proposal-content SHA-256, canonical historical
dataset SHA-256, validation parameters and two replay output hashes.

The exact same read-only dataset snapshot and configuration are evaluated
twice. A mismatch marks the proposal failed and blocks progression. The
validation row stores proposal ID, source commit, dataset hash and
reproducibility status as separate indexed/auditable columns, with the full
report in JSONB. The proposal audit memory also stores the hashes and metrics.

Important boundary: this sandbox does **not** execute a proposed patch or
compare a modified strategy against the baseline. It replays the existing
stored ML feature/outcome evaluator to prove provenance and deterministic
reproducibility for one snapshot. The GitHub ref is pinned at sandbox start;
that does not prove a separately running trading-bot process uses the same
commit. No live source code, strategy, database row, broker order, merge or
deployment is changed. Human review is still required.


- `guardian/economics.py` includes an isolated payout-aware calculator and a
  pure paper-ledger join that requires explicit per-trade stake/payout terms,
  sorts by timezone-aware outcome time, and excludes result/price mismatches.
  It is not yet connected to live reports because those trusted terms are not
  persisted by the source bot.

## Payout-aware economics (isolated calculator)

`guardian/economics.py` now provides a pure, tested calculator for binary
payout outcomes. It computes net P&L, stake-normalized expectancy, profit
factor and equity drawdown only when the caller supplies each trade's result,
stake, payout rate, optional fee/slippage assumptions, and starting equity.
It rejects missing or invalid assumptions rather than inventing them.

This calculator is **not yet wired to the source bot or the virtual paper
ledger**. The source bot still does not persist trusted stake, payout, fees or
slippage for each outcome, so current live performance reports continue to
mark monetary expectancy/profit factor/drawdown unavailable unless actual
net P&L is present. The calculator is for controlled offline/paper analysis;
it does not simulate broker fills or execute orders. See
`docs/PAYOUT_AWARE_ECONOMICS.md`.


## Pure indicator replay primitives

`guardian/indicators.py` now contains isolated Wilder RSI and simple ATR series calculations with explicit warm-up, edge-case, OHLC validation and unit tests. These are independent replay helpers; the live `main.py` calculations have not been replaced or redirected. Source parity still requires sanitized candle-fixture golden tests and branch-by-branch comparison. See `docs/PURE_INDICATORS.md`.


The isolated replay indicator library now also includes EMA crossover and the full MACD formula chain (EMA fast/slow, MACD line, signal line, histogram) with source-style BUY/SELL/HOLD strength rules. All helpers remain offline-only and are not wired into the live signal engine.


The pure replay indicator library now also covers Wilder ADX components, Bollinger bands (population standard deviation, source decision gates), and VWAP (source-compatible volume sanitization). All remain isolated from live signal execution; see `docs/PURE_INDICATORS.md` for known parity boundaries.


`calculate_indicator_snapshot()` exposes the isolated indicator calculations together in one aligned replay record for downstream shadow comparison. It is offline-only and does not replace source bot calculations.


### Historical Similarity + ML Replay

The isolated `guardian/strategy_replay.py` module replays source-compatible feature normalization, weighted historical similarity and recency statistics, and logistic regression training/prediction over caller-supplied point-in-time snapshots. It has no database, network, broker or live-bot dependency. See `docs/PURE_INDICATORS.md` for safety gates and parity limitations.


## Golden replay parity checks

Pinned formula comparisons against the source snapshot and their exact limitations are documented in [`docs/GOLDEN_REPLAY_PARITY.md`](docs/GOLDEN_REPLAY_PARITY.md). Passing these tests does not mean full live-strategy or production parity has been proven.


## End-to-end Guardian pipeline replay

The approval-gated offline feature → historical evidence → ML training/prediction → final decision orchestrator is documented in [`docs/END_TO_END_PIPELINE_REPLAY.md`](docs/END_TO_END_PIPELINE_REPLAY.md). It is Guardian-side composition only, not source-vs-live-bot parity or a full strategy backtest.

- `guardian/shadow.py`: approval-gated paired baseline/candidate comparison; `run_paired_candle_strategy_comparison` evaluates both reviewed strategies on identical point-in-time candle prefixes and scores against the next candle close. Not broker-settlement parity.


## Immutable paper-ledger economics terms

Guardian now has a separate append-only `guardian_paper_economic_terms`
table. The private Telegram command
`/paper-terms TRACE_ID STAKE PAYOUT_RATE [FEE] [SLIPPAGE_BPS]` records
explicit assumptions only for an existing integrity-matched paper observation.
A retry with identical values is idempotent; conflicting values are rejected,
not overwritten. No stake, payout or costs are inferred.

Run `/paper-economics [days] STARTING_EQUITY` to calculate net P&L,
stake-normalized expectancy, profit factor and drawdown from those explicit
terms. Mismatched outcomes and observations without terms are excluded and
reported separately. The estimate is not a broker statement, does not model
fills/settlement, and must not be interpreted as live account performance.


## Guardian database backup and recovery

A verified logical-backup utility is available in `guardian.backup`.
It uses only `GUARDIAN_DATABASE_URL`, creates custom-format PostgreSQL dumps,
checks them with `pg_restore --list`, and stores a SHA-256 manifest. Configure
`GUARDIAN_BACKUP_DIR` on persistent protected storage. Commands and the manual
recovery procedure are documented in [BACKUP_RECOVERY.md](docs/BACKUP_RECOVERY.md).

An optional separate scheduler is available as
`python -m guardian.backup_scheduler`; it is disabled by default and requires
explicit opt-in plus a mounted persistent protected volume. It creates an
initial backup, repeats on a bounded interval, and prunes only verified old
archives after a successful create. See [BACKUP_RECOVERY.md](docs/BACKUP_RECOVERY.md).

This remains a backup utility, not a complete production disaster-recovery
service: encryption, off-site replication, and an isolated restore drill still
need infrastructure configuration and verification. Recovery is intentionally
manual and must target a separate database.


### Paper observer evidence rules

Guardian's read-only Paper Ledger records only trace-correlated source signals
whose outcome transaction was committed. It does not send broker orders or
write to the source database. Trace IDs must be valid UUIDs; the outcome time
must be explicitly present and timezone-aware; symbol/timeframe and finite
prices are required. Result/price mismatches remain visible in the observation
count but are excluded from matched win/loss/draw rates and average gross return.
The Telegram summary also shows the ten largest integrity-matched asset/timeframe
segments; mismatched outcomes are excluded from every segment. Repeated syncs
are idempotent, including mismatch counters. The worker
queries Guardian-owned storage for unledgered outcome/decision pairs rather
than relying on a rolling 48-hour event window. It processes bounded batches
and resumes from the remaining unledgered records after restart.

The ledger is not an independent strategy backtest, and gross price return
excludes fees, spread, slippage and settlement rules.

The source inventory deliberately distinguishes formula-step traces,
aggregated helper calculations (including numeric sanitization, clamping and
indicator-opinion assembly), function-boundary traces, and functions that have
no direct trace instrumentation. It never labels a function as fully captured
based only on a boundary event.

## PostgreSQL integration tests

The CI workflow starts a disposable PostgreSQL 16 service and runs the
integration tests in `tests/test_postgres_integration.py` against the
dedicated `guardian_test` database. Each test run creates a uniquely named
temporary schema, initializes the Guardian schema inside it, and drops only
that schema afterward. The test module refuses a database name that does not
contain `test` and refuses URLs matching configured Guardian or source-bot
database URLs.

To run these tests locally, install the project requirements and point
`GUARDIAN_TEST_DATABASE_URL` at a disposable database whose name contains
`test`:

```bash
GUARDIAN_TEST_DATABASE_URL=postgresql://postgres:postgres@localhost:5432/guardian_test \
  PYTHONPATH=. python -m unittest tests.test_postgres_integration -v
```

Never point this variable at a production or live Trading-AII database.
