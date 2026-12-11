# Railway deployment plan (not deployed)

This file prepares the Railway setup for later. No Railway project or service is
created by committing this document.

## Service layout

- Create a **separate Railway service** for Guardian; do not run the worker as
  part of the Trading-AII signal process.
- Connect the GitHub repository
  `abdulmotin0131061-cpu/Trading-AII`.
- Select branch `guardian-foundation` while the work is under review.
- Set the service Root Directory to `/Trading-AII-Guardian`.
- Use the included `Dockerfile`. Its command is
  `python -m guardian.runner`.
- Attach a **separate PostgreSQL service/database** for Guardian only.
- Do not connect the Guardian worker to the live Trading-AII database.

## Required Railway variables

| Variable | Purpose |
|---|---|
| `GUARDIAN_DATABASE_URL` | Railway's private connection URL for the dedicated Guardian PostgreSQL database |
| `GUARDIAN_TELEGRAM_BOT_TOKEN` | New Telegram bot token reserved for Guardian |
| `GUARDIAN_TELEGRAM_CHAT_ID` | Chat/group receiving Guardian alerts |

Optional variables:

- `GUARDIAN_POLL_SECONDS=60`
- `GUARDIAN_TIMEZONE=Asia/Dhaka`
- `GUARDIAN_LOG_LEVEL=INFO`
- `GUARDIAN_LLM_ANALYSIS_ENABLED=false` (keep disabled initially)

Do not put credentials in GitHub files, Docker build arguments, or this document.
Enter them only in Railway's service Variables/secret interface.

## Pre-deployment checks

1. Rotate previously exposed source-bot API keys, Telegram token and database
   credentials.
2. Review and approve the draft PR only after the source-bot environment has
   been configured safely. The PR is not merged by this plan.
3. Create the dedicated Guardian PostgreSQL database.
4. Create a new Telegram bot and add it to the destination chat.
5. Add the required variables to the Guardian service.
6. Deploy as a worker (no public HTTP service is required).
7. Verify database schema initialization, worker startup, one test alert, and a
   daily report before treating the service as operational.
8. Confirm that source-bot trace events arrive in the Guardian database.

## Important

A separate Guardian worker cannot observe the source bot's in-memory calculations
unless the source bot has the Guardian bridge installed and is configured to send
events to the Guardian database. The source bot's existing trading database must
remain separate and must never be used as Guardian's writable audit database.


## Optional backup service (only after persistent volume setup)

Create another separate Railway service using the same repository and
`/Trading-AII-Guardian` root directory. Attach a persistent volume mounted at
`/data`, then override the start command to
`python -m guardian.backup_scheduler`. Give it the Guardian-only
`GUARDIAN_DATABASE_URL`, `GUARDIAN_BACKUP_DIR=/data/guardian-backups`, and
`GUARDIAN_BACKUP_SCHEDULER_ENABLED=true`. The mount parent must already exist;
the scheduler fails closed if it is missing. Configure interval/retention/retry
variables as required. Do not start this service until the volume is confirmed
persistent and access-controlled. Encryption, off-site replication and a
restore drill remain separate operator tasks.
