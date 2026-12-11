# Guardian worker deployment

Deploy this folder as a **separate worker/service**, not inside the trading bot's
live process. The included Dockerfile runs `python -m guardian.runner`.

Required environment variables:
- `GUARDIAN_DATABASE_URL`: dedicated Guardian PostgreSQL database (read/write).
- `GUARDIAN_TELEGRAM_BOT_TOKEN`: a new Telegram bot token reserved for Guardian.
- `GUARDIAN_TELEGRAM_CHAT_ID`: destination chat ID.
- Optional `TRADING_AII_READONLY_DATABASE_URL`: source bot PostgreSQL URL using a dedicated SELECT-only database role. Guardian also sets each source transaction read-only; without this setting, lifecycle reconciliation is disabled.
- Optional: `GUARDIAN_POLL_SECONDS` (default 60), `GUARDIAN_LOG_LEVEL`.

Never set `GUARDIAN_DATABASE_URL` to the source bot database. Never copy the
source bot's credentials into this service. The worker does not execute trades
and does not deploy code.

## Manual deployment checklist
1. Create a separate PostgreSQL database for Guardian.
2. Create a dedicated Telegram bot and add it to the intended chat.
3. Deploy this directory as a Docker worker on your chosen host.
4. Add the three required environment variables in the host's secret manager.
5. Check startup logs and confirm a Guardian heartbeat/trace appears.
6. Keep the service in alert-only mode until test alerts and the daily report
   are verified.

No cloud host, database, or Telegram credentials are provisioned by this repo.
No deployment has been triggered automatically.

## Independent watchdog process

Run a **second process/service** using the same dedicated Guardian database and
Guardian Telegram bot credentials. Override the container command with:

```bash
python -m guardian.watchdog
```

The main worker writes `worker_heartbeat_at` to Guardian PostgreSQL. The
watchdog checks it every `GUARDIAN_WATCHDOG_POLL_SECONDS` (default 30 seconds)
and alerts if it is older than `GUARDIAN_WATCHDOG_STALE_SECONDS` (default
180 seconds). It sends one alert per outage and a recovery message after the
worker resumes. Keep this watchdog in a separate service/process; running it
inside the same worker cannot detect that worker's death.

The watchdog depends on the Guardian database and Telegram being reachable.
If the Guardian database itself is unavailable, it logs that limitation; a
separate external uptime monitor is still recommended for database/network
outages. It does not auto-restart or modify the Trading-AII signal bot.


## Health and integrity monitoring

The worker runs periodic health checks (default every five minutes) for:
- Guardian PostgreSQL connectivity and required Guardian tables.
- Source PostgreSQL connectivity, enforced read-only transaction mode, and the
  required `trades` columns used by lifecycle reconciliation.
- Market-data provider TCP reachability and freshness/error rates from observed
  API response trace events. TCP reachability does not prove provider
  authentication, quota availability, or candle correctness.
- Telegram API TCP reachability when Guardian Telegram credentials are set.
- Trace-writer thread liveness, queue utilization, persistence retries/failures and
  dropped events.
- Enabled backup destination existence, writability and free space; durable
  volume attachment itself cannot be proven by the health check.
- Disk free space, system memory availability, process peak RSS, CPU load and
  system/database clock offset.

Health checks are evidence monitors, not automatic repair actions. A missing
optional source read-only database is reported as not configured; lifecycle
reconciliation is then unavailable. Missing recent market-data events are
reported as unknown rather than a confirmed provider outage.

The independent watchdog only monitors the main worker heartbeat. It must run
in a separate service/process and shares the Guardian database and Telegram
delivery path. If the Guardian database or Telegram network is unavailable,
the watchdog cannot reliably send an alert; configure an external uptime
monitor for those independent failure domains.


## Read-only paper outcome ledger

The main worker syncs trace-correlated source decisions and committed
`outcome.verification` events into the Guardian-owned
`guardian_paper_observations` table every five minutes. The ledger is
idempotent by trace ID and performs no writes to the source trading database.
Run the updated Guardian schema before enabling it. Use the private Telegram
command `/paper [days]` to inspect the summary.

This is a virtual, read-only outcome ledger, not a broker paper-trading account.
It excludes spread, fees, slippage, latency and broker/platform settlement
rules; it uses the source bot's Twelve Data expiry-open comparison. It does not
validate an alternative strategy or prove profitability.


## Proposal validation sandbox requirements

For the approval-gated `/run-validation` sandbox, configure
`TRADING_AII_GITHUB_REPO` (for example, `owner/repository`) and
`TRADING_AII_GITHUB_REF` to the exact branch/tag the operator intends to
validate. The sandbox resolves that ref to a commit SHA at run start and
records the `main.py` Git blob SHA plus evaluator, proposal, dataset and
replay hashes. If the repository/ref cannot be resolved, it fails closed.
Private repositories require a read-only `TRADING_AII_GITHUB_TOKEN`.

Apply the updated Guardian schema to add provenance columns to
`guardian_validation_runs`. The sandbox runs the same read-only historical
ML feature/outcome evaluation twice against one fetched dataset snapshot;
it does not execute proposal code or a new strategy. A reproducibility
mismatch blocks progression. The pinned GitHub ref does not attest to the
commit running in a separate live bot process.


## Optional scheduled backup service

Run scheduled backups as a **separate service/process**, not inside the main
Guardian worker. Attach a persistent protected volume mounted at `/data`, and
set `GUARDIAN_BACKUP_DIR=/data/guardian-backups`. The parent mount directory
must already exist and be writable; the scheduler refuses to start if it is
missing. Override the service command with:

```bash
python -m guardian.backup_scheduler
```

Set `GUARDIAN_BACKUP_SCHEDULER_ENABLED=true`,
`GUARDIAN_BACKUP_INTERVAL_HOURS=24`,
`GUARDIAN_BACKUP_RETENTION_DAYS=30`, and
`GUARDIAN_BACKUP_RETRY_MINUTES=15`. Give this service the Guardian-only
`GUARDIAN_DATABASE_URL`; never point it at the source trading database.
Verify a generated archive with `python -m guardian.backup verify PATH`.

A mounted path is not proof of encryption, off-site replication or successful
restore. Configure those separately and perform a restore drill into a
different database before relying on the backups. Do not run the scheduler
until the persistent volume and its access controls have been verified.
