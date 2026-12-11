# Guardian database backup and recovery runbook

## Scope and safety

The backup utility reads only `GUARDIAN_DATABASE_URL`. It does not inspect,
dump, or restore the Trading-AII source bot database. Keep the Guardian database
separate and use a dedicated PostgreSQL role.

The utility creates PostgreSQL custom-format logical dumps, verifies each dump
with `pg_restore --list`, and writes an adjacent JSON manifest containing file
size, UTC creation time and SHA-256. Files are created with restrictive local
permissions where the operating system supports them. Credentials are passed
through PostgreSQL environment variables, not command-line arguments.

## Requirements

- PostgreSQL client tools `pg_dump` and `pg_restore` installed and on PATH.
- `GUARDIAN_DATABASE_URL` set to the dedicated Guardian database.
- `GUARDIAN_BACKUP_DIR` set to a persistent, access-controlled disk location.
- Disk encryption and off-host replication are infrastructure responsibilities;
  this module does not encrypt or upload backups.

## Commands

From `Trading-AII-Guardian`:

```bash
python -m guardian.backup create
python -m guardian.backup verify ./guardian-backups/guardian-YYYYMMDDTHHMMSSZ.dump
python -m guardian.backup prune --retention-days 30
```

Pruning removes only old archives that pass manifest hash and PostgreSQL archive
verification. Corrupt or unverifiable backups are retained for manual review. Symbolic-link
archives, manifests, backup directories and scheduler destination paths are
rejected or skipped; retention never follows a symlink to delete its target.
An optional separate scheduler process is available:

```bash
GUARDIAN_BACKUP_SCHEDULER_ENABLED=true python -m guardian.backup_scheduler
```

It creates a backup immediately, then repeats at
`GUARDIAN_BACKUP_INTERVAL_HOURS` (default 24). After a successful backup it
prunes only verified archives older than `GUARDIAN_BACKUP_RETENTION_DAYS`
(default 30). Failures are logged and retried after
`GUARDIAN_BACKUP_RETRY_MINUTES` (default 15); pruning is skipped if creation
fails. A one-off cycle can be run with
`python -m guardian.backup_scheduler --once`.

The scheduler is disabled by default and must run as a separate process.
Set `GUARDIAN_BACKUP_DIR` to an actually mounted persistent, protected volume
before enabling it. A path such as `/data/guardian-backups` is only an example. The scheduler
requires the volume's parent directory to already exist and be writable, so a
missing mount fails closed instead of silently creating a local directory.
The code still cannot prove that an existing path is durable storage. An
external scheduler (Railway cron or host cron) is also supported.

## Recovery procedure (manual, never automatic)

1. Stop Guardian workers to avoid writes during recovery.
2. Create a fresh, separate PostgreSQL recovery database. Do not use the live
   Trading-AII database or overwrite the only Guardian database.
3. Run `python -m guardian.backup verify PATH_TO_DUMP`.
4. Review the manifest, backup age, SHA-256 and archive listing.
5. Restore manually with PostgreSQL `pg_restore` into the new empty recovery
   database using a restricted operator account. Do not use `--clean` against
   a production database.
6. Point a staging Guardian instance at the recovered database and verify
   schema initialization, recent traces, issues, audit memory and paper ledger.
7. Only after human review, update the Guardian connection configuration and
   restart workers. Keep the original database and backup unchanged until the
   recovered instance has been observed.

A successful archive listing proves archive readability, not that a complete
application recovery has been tested. Periodic isolated restore drills remain
required. No live restore, database cutover, encryption, off-site copy or
scheduled backup has been performed by this code change.

## Backup storage health

When the optional scheduler is enabled, Guardian health checks verify that the
configured backup directory exists, is a directory, is writable, and has
available disk space. This is only a path/space check: it cannot prove that a
Railway volume or host mount is durable, encrypted, replicated off-site, or
recoverable. Keep those properties in the deployment checklist and perform a
separate restore drill before relying on backups.
