# Syrion Runtime

The local Python runtime. It listens on `127.0.0.1` with Host/Origin validation, redacted logging
and SQLite migrations, and serves the built dashboard with passkey login (ADR-0013). AI, tools
and the relay arrive in later phases (see `docs/ROADMAP.md`).

## Commands

Run from this folder. [uv](https://docs.astral.sh/uv/) installs Python 3.13 and the dependencies.

| Task | Command |
|---|---|
| Install | `uv sync` |
| Run (dashboard at http://localhost:8765, API under `/api`) | `uv run syrion-runtime` (build the dashboard first: `npm run build -w @syrion/dashboard`) |
| Add a passkey (the first one, or recovery) | `uv run syrion passkey enroll`, then open http://localhost:8765/enroll/ |
| List or revoke passkeys | `uv run syrion passkey list`, `uv run syrion passkey revoke ID` |
| Approve or deny pending requests | http://localhost:8765/approvals/ (nothing proposes requests until Phase 2d adds the first tool) |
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
| `SYRION_DASHBOARD_DIR` | `apps/dashboard/out` | The built dashboard to serve. Without an `index.html` there, only the API is served. |

No secrets are read from environment variables or files. Later phases use Windows Credential
Manager.
