# Syrion Runtime

The local Python runtime. In Phase 1 it serves a health endpoint on `127.0.0.1` with Host/Origin
validation, redacted logging and SQLite migrations. AI, tools and the relay arrive in later phases
(see `docs/ROADMAP.md`).

## Commands

Run from this folder. [uv](https://docs.astral.sh/uv/) installs Python 3.13 and the dependencies.

| Task | Command |
|---|---|
| Install | `uv sync` |
| Run (http://127.0.0.1:8765/api/health) | `uv run syrion-runtime` |
| Verify the audit log hash chain | `uv run syrion audit verify` (add `--database PATH` for another file) |
| Tests | `uv run pytest` |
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
| `SYRION_DATA_DIR` | `~/.syrion` | Holds `syrion.db`. |
| `SYRION_LOG_LEVEL` | `INFO` | |
| `SYRION_ALLOWED_ORIGINS` | `[]` | JSON list, e.g. `["http://localhost:3000"]` for the dashboard dev server. |

No secrets are read from environment variables or files. Later phases use Windows Credential
Manager.
