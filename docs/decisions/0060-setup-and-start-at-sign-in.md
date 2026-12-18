# ADR-0060: `syrion setup`, and start at sign-in with no window

**Status:** Accepted · **Date:** 2026-12-18 · **Builds on:** ADR-0016, ADR-0017, ADR-0052, ADR-0055, ADR-0057

## Context
Phase 10 asks for a setup wizard (dependency checks, Ollama check, secure config, database init,
desktop entry) and an installer that starts Syrion with the PC. Today the owner starts Syrion by
opening PowerShell, going to `services\runtime` and running `uv run syrion-runtime`, and the
window has to stay open. A new PC needs about a dozen commands from DEPLOYMENT.md in the right
order. The exit test of Phase 10 is a fresh install on a second PC that restores a backup and
passes `syrion doctor`.

## Decision
1. **`syrion setup` walks through the install, one question at a time.** In order: Python and Git
   (`syrion doctor`'s checks; the wrong Python stops it); the data folder and database, where a PC
   with no database yet is offered a restore from a backup file; building the dashboard if it is
   missing (`npm ci`, `npm run dashboard:build`); Ollama, with how to install it or an offer to
   pull the models it lacks; voice (off by default); the backup folder; start at sign-in and
   starting Syrion now; a passkey code when there is no passkey; and `syrion doctor` last, whose
   result is the wizard's exit code.
2. **Each step looks before it acts.** A step that is already done says so and moves on, so the
   wizard can be run again at any time, after an update or on a half set up PC. It asks before
   anything big (a download, a build, a restore) and deletes nothing. `--yes` takes each
   question's default, for the installer; questions that need a path (a backup to restore, the
   backup folder) are then skipped.
3. **Start at sign-in is three shortcuts in the owner's own profile**, so no administrator rights
   are needed and Windows lists them under Startup apps: `Startup\Syrion.lnk` runs
   `syrion-background`, `Startup\Syrion tray.lnk` runs `syrion-tray`, and `Programs\Syrion.lnk`
   opens Chat in its own Chrome or Edge window (the browser chosen in Macro settings if it has an
   app window), or `Syrion.url` opens the dashboard in the default browser. `syrion startup
   on|off|show` manages them; `off` removes only those names. A shortcut is written by Windows
   Script Host through PowerShell, with every value passed in an environment variable, never in
   the script text.
4. **`syrion-background` is the runtime with no console.** It is a GUI entry point beside
   `syrion-tray`, logs to `runtime.log` in the data folder (capped like `tray.log`), and exits at
   once when something already listens on the runtime's port, so a sign-in start and a manual
   start never fight.
5. **`syrion runtime start|quit|restart|status` runs and closes it.** `quit` writes `runtime.quit`
   in the data folder; the runtime, started either way, checks for the file every second and
   shuts down as Ctrl+C does, so a request or job in progress ends normally. A request left from
   before a start is removed when the runtime starts. `quit` is named apart from `syrion stop`,
   which is the emergency stop and leaves the runtime running.
6. **Both programs run as the signed-in owner**, as `uv run syrion-runtime` does today. The
   separate runtime account (ADR-0017, F-01) stays a Task Scheduler task set up with
   `Set-SyrionAccess.ps1`, and the owner turns start at sign-in off when using it.

## Consequences
- A new PC is: get the code and the tools, `uv sync`, `uv run syrion setup`. The Windows
  installer script (next) installs the tools, gets the code and runs `syrion setup --yes`; the
  upgrade command can use `syrion runtime quit` and `start` around an update.
- Restoring a backup no longer needs the runtime's window to be found and closed: `syrion runtime
  quit` closes it, and `syrion backup restore` says so.
- `syrion-background.exe` and `syrion-tray.exe` live in `services\runtime\.venv\Scripts`, so the
  shortcuts break if the repository moves; `syrion startup on` writes them again.
- Anything that can write to the data folder can close the runtime. That is the owner (and the
  runtime account), who could end the process anyway, so the request carries no secret.
- Running from the Startup folder means the runtime starts only after the owner signs in, not at
  boot. That is the intent: Syrion is a personal assistant used while signed in.
