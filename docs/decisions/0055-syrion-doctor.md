# ADR-0055: `syrion doctor`, a read-only check of the install

**Status:** Accepted · **Date:** 2026-12-17 · **Builds on:** ADR-0017, ADR-0018, ADR-0033, ADR-0051, ADR-0052

## Context
Phase 10 needs a Windows installer and setup wizard, and its exit criterion is that "a fresh
install on a second Windows PC restores from backup and passes the smoke tests". Before an
installer or a wizard can say "done", something has to know what a working install looks like.
That knowledge was spread over `syrion models`, `syrion voice status`, `syrion backup show`,
`syrion audit verify` and `syrion status`, and some of those migrate the database as they open it,
so none of them could be run against an install that might be broken.

## Decision
1. **One command, `syrion doctor`, checks everything Syrion needs on this PC** and prints, for
   each problem, the command that fixes it. `--json` prints the same checks for scripts (the
   installer). It exits 1 when any check fails, else 0.
2. **It is read-only.** The database is opened with `mode=ro`, never created or migrated; Ollama
   is only asked for its version and model list; nothing is downloaded, started or deleted. So it
   is safe to run at any time, with the runtime running or not, and on someone else's PC.
3. **Three outcomes.** `fail` means Syrion cannot work: Python is not 3.13, the data folder or
   database is missing or unreadable, the database is from a newer Syrion, the audit chain is
   broken, Ollama is not reachable, the default chat model is not pulled, or the dashboard is not
   built. `warn` means Syrion works with less: no Git, a database waiting for its update on the
   next start, an engaged emergency stop, no or stale backups, old pre-migration database copies
   in the data folder, other models or the search model not pulled, voice not set up. `ok` is
   everything else. Whether the runtime is running is reported, never a problem.
4. **Old pre-migration copies (`syrion.db.before-*`) are a warning.** They hold old chats and the
   audit log, unencrypted, outside the backups. The doctor names them and says to delete them once
   a backup exists; it never deletes them itself.
5. **It is the smoke test.** The installer (next) runs it last, and the Phase 10 exit check is a
   restored install on a second PC with no `fail`.

## Consequences
- Each later Phase 10 step (installer, setup wizard, configuration import, upgrade guide) ends
  with `syrion doctor` instead of its own checks.
- The separate runtime account (F-01) is not checked yet: the installer decides how it is offered,
  and the doctor gains that check with it.
- A new requirement (a model, a tool) needs a check here, or the doctor reports a working install
  that isn't.
