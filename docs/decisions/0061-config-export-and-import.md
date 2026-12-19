# ADR-0061: Settings as a file: `syrion config export` and `import`

**Status:** Accepted · **Date:** 2026-12-18 · **Builds on:** ADR-0017, ADR-0029, ADR-0033, ADR-0052, ADR-0057, ADR-0060

## Context
Phase 10 asks for export and import of configuration. A backup (ADR-0052) already carries
everything to a new PC, data included, but there was no way to see the settings at a glance, to
keep them apart from the data, or to start a new PC fresh with the same setup. The settings are
spread over a dozen `syrion` commands (`vault set`, `roots add`, `apps add`, `cloud limits set`,
`relay enable`, ...) and live in the database's `runtime_meta`, `roots` and `cloud_limits` tables.

## Decision
1. **`syrion config export FILE` writes a readable JSON file** with what the owner chose through
   `syrion` commands at the PC: the vault, Job Finder, projects and backup folders; the roots
   (private or restricted); which sources are on; the apps list and its browser; cloud limits the
   owner changed; the relay's address when it is on; and wake by voice. It writes a new file
   only, never over one that is there. The file has a version number (`syrion_config: 1`).
2. **Nothing secret, and no data.** API keys, the relay's device token, passkeys, paired devices,
   chats, notes and the audit log stay out. A backup carries those. Export and import both say so.
3. **Permissions that need a passkey are listed, not imported.** Chat search and Morning brief
   switches last 90 days and are turned on with a passkey, and adding a website to check needs
   one (ADR-0039). The file lists them under `turn_on_again`, and import names them so the owner
   can turn them on again in the dashboard. A file can't grant what a passkey guards.
4. **Import shows the plan, asks, then goes through the usual stores.** Each line is `+` (a
   change) or `=` (already so). Nothing happens without `y` or `--yes`. Each change is made by
   the same store and check a `syrion` command uses, so it is audited the same way and refused
   for the same reasons (a folder this PC doesn't have, a backup folder inside a root). A refusal
   is reported and the rest go on; the exit code is 1 if any was refused.
5. **Import only adds and sets.** It never removes an app or root, or turns a source or switch
   off, so it can merge into a PC that is already set up. Running it again changes nothing.
6. **`syrion setup` offers it.** On a PC with no data, if the owner starts fresh instead of
   restoring a backup, the wizard asks for a settings file and imports it, before the backup
   folder and start at sign-in steps.
7. **A file is checked before anything changes:** at most 256 KB, JSON, version 1, and each field
   of the right type. A file from a newer Syrion asks the owner to update first.

## Consequences
- The settings of one PC can be read, kept with the backups, and used to set up another, with
  the passkey-guarded permissions and secrets set again by hand.
- Import needs the owner at the PC: it is a command-line action, like the commands it stands in
  for. A tampered file could add an app or a root, so import lists every change before it asks,
  and each read in a root still needs approval.
- The file holds folder paths, app names and the relay's address. These aren't secrets, but they
  are personal, so DEPLOYMENT.md says to keep the file where the backups are.
- A new setting kept with a `syrion` command is added to the file in the same change that adds
  the command, or the file falls behind.
