# ADR-0062: `syrion update`, with a backup first and a way back

**Status:** Accepted · **Date:** 2026-12-19 · **Builds on:** ADR-0052, ADR-0055, ADR-0060

## Context
Phase 10 asks for an upgrade path. Until now each update was done by hand after a merge: `git
pull`, `uv sync` if the Python packages changed (which fails while Syrion runs, because Windows
won't replace a program in use), `npm ci` and a dashboard build if the dashboard changed, a restart,
and `syrion doctor`. Knowing which steps an update needs means reading what changed. A mistake
can leave Syrion half updated, with no backup made just before.

## Decision
1. **`syrion update` looks before it acts.** The code must be a Git copy on a branch that follows
   one on GitHub, with no changed files and no commits of its own. The update is then a
   fast-forward and loses nothing of the owner's. Otherwise it says what to do and stops. It
   lists the new commits and the steps it will take, and asks. `--check` stops there and changes
   nothing; `--yes` doesn't ask.
2. **A backup comes first.** It is made by hand, so the daily clean-up never deletes it. With no
   backup there is no update.
3. **Only the steps the changes need.** Close Syrion if it runs; `git merge --ff-only`; `uv sync`
   when `pyproject.toml` or `uv.lock` changed; `npm ci` when a `package.json` or the lock file
   changed, and the dashboard build when the dashboard or its packages changed, if the dashboard
   is built on this PC; start Syrion again if it was running; and `syrion doctor` from the new
   code, whose result is the exit code. The database is upgraded when Syrion starts, as before.
4. **Programs in use are renamed, not replaced.** `syrion.exe` runs the update itself, and the
   tray may be running, so before `uv sync` the `syrion*.exe` files are renamed to `*.exe.old`.
   Windows allows that for a running program. uv writes new ones; a file uv didn't write again is
   put back, and the old ones are deleted then or by the next update.
5. **A failed step stops the update and shows the way back.** It prints `git reset --keep` to the
   commit it started from, `uv sync`, and `syrion backup restore` with the backup it made.
   Syrion isn't started on half-updated code. A note in the data folder (`update-pending.json`)
   remembers the update. The next `syrion update` reuses its backup and finishes the steps from
   where the update started, even when there is nothing new to get.
6. **The upgrade guide** in DEPLOYMENT.md gives the same steps by hand, for a copy that isn't a
   Git checkout or when the command can't run.

## Consequences
- An update is one command. The steps it takes come from the files that changed, not from
  the owner's memory.
- The code comes from the branch the copy follows on GitHub, at the commit it has there. A
  change to that branch reaches the PC only when the owner runs the update and agrees to it.
- The command doesn't merge, rebase or stash, so the owner's own work in the copy stays theirs
  to sort out first.
- The tray keeps running its old program until the next sign-in or until it is opened again.
