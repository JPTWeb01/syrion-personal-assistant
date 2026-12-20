# Syrion Runtime

The local Python runtime. It listens on `127.0.0.1` with Host/Origin validation, redacted logging
and SQLite migrations, and serves the built dashboard with passkey login (ADR-0013). The first
tools, `files.read` and `files.list`, read only inside folders the owner allows (ADR-0014). The
LLM router sends requests to Ollama on this PC (ADR-0018), and the resource guard refuses a model
that would not fit in free VRAM (ADR-0019). Chat, the agents, voice, the relay client, backups and
updates run here too; [ARCHITECTURE.md](../../docs/ARCHITECTURE.md) §4.1 lists each package.

## Commands

The full list is in [docs/COMMANDS.md](../../docs/COMMANDS.md); these are the main ones with more
detail.

Run from this folder. [uv](https://docs.astral.sh/uv/) installs Python 3.13 and the dependencies.

| Task | Command |
|---|---|
| Install | `uv sync` |
| Run (dashboard at http://localhost:8765, API under `/api`) | `uv run syrion-runtime` (build the dashboard first: `npm run build -w @syrion/dashboard`) |
| Add a passkey (the first one, or recovery) | `uv run syrion passkey enroll`, then open http://localhost:8765/enroll/ |
| List or revoke passkeys | `uv run syrion passkey list`, `uv run syrion passkey revoke ID` |
| Allow a folder for file tools | `uv run syrion roots add PATH` (add `--restricted` for a folder inside it that must never be read) |
| List or remove allowed folders | `uv run syrion roots list` (add `--json` for scripts), `uv run syrion roots remove ID` |
| Choose the backup folder (ADR-0052) | `uv run syrion backup set H:\Syrion-backups` (outside the data folder and every allowed folder; its permissions are limited to you). Syrion then makes one backup a day while it runs and keeps the newest 14 |
| Back up now, list, check | `uv run syrion backup create`, `uv run syrion backup list`, `uv run syrion backup verify NAME`; `uv run syrion backup` shows the status |
| Restore a backup | Stop Syrion, then `uv run syrion backup restore NAME` (type `RESTORE` to confirm). The current database is kept beside it as `syrion.db.before-restore-…` |
| Set up the `syrion-runtime` account and folder permissions (Windows, ADR-0017) | From the repository root: `powershell -ExecutionPolicy Bypass -File scripts\windows\Set-SyrionAccess.ps1` shows the plan; add `-Apply` in an administrator PowerShell to make it so, `-Verify` to check later. Run `-Apply` again after adding or removing roots |
| Emergency stop (cancels pending requests, blocks new ones) | `uv run syrion stop` (add `--reason TEXT`), or the Stop button in the dashboard. Resume in the dashboard with your passkey |
| Check whether a stop is on | `uv run syrion status` |
| Tray icon and the Ctrl+Alt+Shift+S stop hotkey (Windows) | `uv run syrion tray`. `uv run syrion startup on` starts it and the runtime at sign-in with no window (ADR-0060); it logs to `tray.log` in the data folder |
| List the models, whether Ollama has them and whether they fit now | `uv run syrion models` (shows the `ollama pull` command for any that are missing, and why a model does not fit) |
| Show CPU, RAM, disk, GPU and what Ollama has loaded | `uv run syrion system` (the dashboard Home page shows the same when signed in) |
| Ask the local model one question | `uv run syrion ask "TEXT"` (add `--model NAME`, or `--think` to see the reasoning; refused while a stop is on, or with `insufficient_resources` when the model does not fit in free VRAM) |
| Set up voice (talk to Chat, replies read aloud) | `uv run syrion voice setup` (about 260 MB, once; add `--model small.en` for the slower, more accurate model, then set `SYRION_VOICE_MODEL=small.en`). Restart the runtime, then choose in Settings → Voice. `uv run syrion voice status` shows what is installed |
| Approve or deny pending requests | http://localhost:8765/approvals/ |
| Verify the audit log hash chain | `uv run syrion audit verify` (add `--database PATH` for another file) |
| Tests | `uv run pytest` (with Ollama running and the models pulled, `SYRION_OLLAMA_TESTS=1` adds live model tests; on a PC with an NVIDIA card, `SYRION_HARDWARE_TESTS=1` reads the real GPU) |
| Lint and format check | `uv run ruff check . && uv run ruff format --check .` |
| Type check | `uv run mypy` |
| Dependency audit | `uv export --frozen --no-emit-project --all-groups --format requirements-txt -o req.txt` then `uv run pip-audit -r req.txt --no-deps --disable-pip` |
| Export the OpenAPI contract | `uv run python scripts/export_openapi.py` |

## Settings

Environment variables, all optional:

| Variable | Default | Notes |
|---|---|---|
| `SYRION_PORT` | `8765` | |
| `SYRION_HOST` | `127.0.0.1` | Loopback addresses only; anything else is refused at startup. |
| `SYRION_VOICE_MODEL` | `base.en` | Speech to text model: `base.en` (fast) or `small.en` (more accurate, about 3.5 times slower). Install it first with `syrion voice setup --model NAME` (ADR-0051). |
| `SYRION_DATA_DIR` | `~/.syrion` | Holds `syrion.db`. `Set-SyrionAccess.ps1 -Apply` moves the data to `%ProgramData%\Syrion` and sets this for the whole machine. |
| `SYRION_LOG_LEVEL` | `INFO` | |
| `SYRION_ALLOWED_ORIGINS` | `[]` | JSON list, e.g. `["http://localhost:3000"]` for the dashboard dev server. |
| `SYRION_DASHBOARD_DIR` | `apps/dashboard/out` | The built dashboard to serve. Without an `index.html` there, only the API is served. |
| `SYRION_OLLAMA_URL` | `http://127.0.0.1:11434` | `http://`, a loopback IP and a port only; a host name or another address is refused at startup. |
| `SYRION_OLLAMA_KEEP_ALIVE` | `5m` | How long Ollama keeps a model loaded after a reply, e.g. `0`, `30s`, `10m`. |
| `SYRION_BACKUP_TIMER` | `true` | `false` stops the daily backup; `syrion backup create` still works. |

No secrets are read from environment variables or files. API keys and the relay's keys are in
Windows Credential Manager (`syrion keys set`).
