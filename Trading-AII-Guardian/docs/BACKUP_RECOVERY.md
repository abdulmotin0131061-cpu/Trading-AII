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
verification. Corrupt or unverifiable backups are retained for manual review.
Schedule `create` with an external scheduler (Railway cron or host cron) only
after the persistent volume and backup destination are configured.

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
