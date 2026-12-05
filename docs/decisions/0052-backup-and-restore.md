# ADR-0052: Daily backups of Syrion's database, and restore at the PC

**Status:** Accepted · **Date:** 2026-12-05 · **Builds on:** ADR-0021, ADR-0025, ADR-0029, ADR-0030

## Context
Everything Syrion keeps lives in one SQLite database in the data folder (`~/.syrion\syrion.db`, or
`%ProgramData%\Syrion` after `Set-SyrionAccess.ps1 -Apply`): approvals, the hash-chained audit log,
chats, the search index, sources, roots and settings. A failed disk or a bad upgrade loses all of
it, and Phase 10's exit test is a second PC restoring from a backup. DEPLOYMENT §4 planned
encrypted backups with a recovery passphrase.

## Decision
1. **What a backup is.** One zip, `syrion-backup-YYYYMMDD-HHMMSS.zip` (UTC; `-manual` added when
   made by hand), holding exactly `manifest.json` and `syrion.db`. The database is a consistent
   snapshot taken with SQLite's online backup, so the runtime keeps running. In the snapshot the
   `sessions` and `auth_challenges` tables are emptied, the journal mode is DELETE, it is
   vacuumed, and it must pass `PRAGMA integrity_check` before it is written. The manifest records
   the format, Syrion's version, the time, the schema revision, the database's size and SHA-256,
   the emptied tables and each table's row count.
2. **What is never in it.** API keys, the GitHub token, the relay token and every paired device's
   envelope keys are in Windows Credential Manager, not the database (ADR-0021, ADR-0025), so no
   backup holds them. Passkeys are stored as public keys only and are kept. Notes are the
   owner's vault and are not copied; note backups (ADR-0030) stay in the data folder.
3. **Not encrypted, by the owner's choice.** The owner chose plain backups over a recovery
   passphrase, accepting that anyone who can read the folder can read the copy (chats, audit
   log, search index). To limit that:
   - the folder is set only at the PC with `syrion backup set PATH`, never from a page, phone or
     agent;
   - it may not be a drive root, may not be, hold or sit inside the data folder, and may not
     overlap an allowed folder (a root), so no file tool can read it;
   - once chosen it is added to the folders roots may never cover, like the data folder;
   - its permissions are replaced (`icacls /inheritance:r`) with full control for the owner's
     Windows account, SYSTEM and Administrators only (and `syrion-runtime` when that account
     exists).
   A passphrase can be added later as format 2 without changing restore of format 1.
4. **Daily, keeping 14.** While the runtime runs it looks every 10 minutes and makes a backup when
   24 hours have passed since the newest automatic one. After each it deletes automatic backups
   beyond the newest 14. Backups made by hand are never deleted. A failure (drive missing, disk
   full) is recorded and shown; it is tried again on the next look. `SYRION_BACKUP_TIMER=false`
   turns the timer off.
5. **Checking a backup.** `syrion backup verify FILE` refuses anything that is not a zip of exactly
   those two files, a manifest it can't read, a schema revision this version doesn't know, a
   database over 64 GiB, a size or SHA-256 that doesn't match, a database that fails the
   integrity check, or a schema or row counts that differ from the manifest. Nothing is unpacked
   beside the backup.
6. **Restore, only with Syrion stopped.** `syrion backup restore FILE` refuses while anything
   answers on the runtime's address, checks the backup as in 5, asks the owner to type
   `RESTORE` (or `--yes`), moves the current database aside as `syrion.db.before-restore-<time>`
   (never deleted by Syrion), puts the backup's database in place, upgrades it to the current
   schema, and adds a `backup.restored` audit event. On a new PC the owner then enrolls a passkey
   (passkeys made on the old PC's authenticator stay listed), and sets API keys and the relay up
   again.
7. **Shown on Settings.** `GET /api/backup` (signed in) returns the folder, whether it is there,
   the newest backup, the count and size, whether the newest is over 3 days old, and the last
   error. The Settings card is read-only; making, verifying and restoring are commands at the PC.
8. **Audited.** `backup.folder_set`, `backup.created`, `backup.failed`, `backup.restored`.

## Consequences
- A lost or stolen backup drive exposes Syrion's chats, audit log and index in plain form. The
  owner accepted this; SECURITY §11a and DEPLOYMENT §4 say so.
- Restore replaces the whole database: anything after the backup is gone from Syrion, though the
  replaced database is kept beside it.
- The timer only runs while Syrion runs, so a PC left off has no new backups; Settings warns
  after 3 days.
