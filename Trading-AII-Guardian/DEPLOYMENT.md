# Guardian worker deployment

Deploy this folder as a **separate worker/service**, not inside the trading bot's
live process. The included Dockerfile runs `python -m guardian.runner`.

Required environment variables:
- `GUARDIAN_DATABASE_URL`: dedicated Guardian PostgreSQL database (read/write).
- `GUARDIAN_TELEGRAM_BOT_TOKEN`: a new Telegram bot token reserved for Guardian.
- `GUARDIAN_TELEGRAM_CHAT_ID`: destination chat ID.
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
