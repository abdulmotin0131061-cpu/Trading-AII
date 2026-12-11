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
