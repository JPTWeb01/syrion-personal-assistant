# Contributing

Syrion has one owner. These rules keep `main` releasable and the history reviewable, and they apply
to AI assistants working in the repository as well.

## Workflow

- Never commit to `main`. Work on a short-lived branch: `feat/`, `fix/`, `security/`, `docs/`,
  `chore/`.
- Open a pull request and merge only when CI is green. Use **Rebase** or **Squash**, never a merge
  commit (history stays linear).
- Commit messages follow [Conventional Commits](https://www.conventionalcommits.org/).
- Branch rules are saved on GitHub but not enforced, because GitHub enforces rulesets on private
  repositories only on paid plans ([ADR-0001](docs/decisions/0001-repository-and-workflow.md)).
  Following this workflow is what protects `main`.

## Requirements

| Tool | Version | Notes |
|---|---|---|
| [uv](https://docs.astral.sh/uv/) | 0.13+ | Installs Python 3.13 itself |
| Node.js | 24 (22 minimum) | npm workspaces; one lockfile at the root |
| Docker | any recent | Only for the relay's tests; PHP and Composer run inside it |

## Setup

```sh
npm ci                                  # dashboard + contracts
cd services/runtime && uv sync          # runtime
npx --prefix apps/dashboard playwright install chromium   # once, for e2e tests
```

## Everyday commands

Every `syrion` and `uv` command is in [docs/COMMANDS.md](docs/COMMANDS.md).

| Area | Command (run from) |
|---|---|
| Runtime: run | `uv run syrion-runtime` (services/runtime) |
| Runtime: all checks | `uv run ruff check . && uv run ruff format --check . && uv run mypy && uv run pytest` |
| Dashboard: dev server | `npm run dashboard:dev` (root) |
| Dashboard: all checks | `npm run format:check && npm run lint && npm run typecheck && npm run build && npx playwright test` (apps/dashboard) |
| Relay: all checks | `docker compose -f compose.test.yaml run --rm --build test`, then `docker compose -f compose.test.yaml down -v` (services/relay) |
| Contracts: after changing the API | `uv run python scripts/export_openapi.py` (services/runtime), then `npm run contracts:generate` (root). Commit both files. |

To see live runtime data in `next dev`, start the runtime with
`SYRION_ALLOWED_ORIGINS='["http://localhost:3000"]'` and the dashboard with
`NEXT_PUBLIC_RUNTIME_URL=http://127.0.0.1:8765`.

## What CI checks

| Job | Checks |
|---|---|
| What changed | Decides whether a pull request needs the Python tests (below) |
| Runtime | Ruff lint and format, mypy (strict), pytest (incl. Host/Origin, redaction and migration tests), pip-audit |
| Runtime (Windows) | mypy and pytest on Windows, for the file tools' Windows APIs and the real ACL script |
| Contracts | Regenerates OpenAPI and TypeScript types; fails if they differ from the committed files |
| Dashboard | npm audit, Prettier, ESLint, TypeScript, static build, Playwright + axe (WCAG 2.2 AA) at 360/768/1280/1920 px |
| Relay | Composer audit, PHPStan (level 9), PHPUnit against a real database, on PHP 8.2/8.4 × MySQL 8.4/MariaDB 11.4 |
| Secret scan | Gitleaks over the full history |
| SBOM | SPDX bill of materials from the lockfiles, kept as a build artifact |

A pull request that changes only `apps/dashboard/`, `docs/` or top-level Markdown files skips the
two pytest steps, since those tests never read them. Every other step and job still runs, including
lint, mypy and pip-audit. Any other path, a moved file, or any doubt runs the tests, and every push
to `main` runs them all. The rule is `scripts/ci/needs-python-tests.sh`.

## Adding a dependency

Justify it in the pull request, pin it (lockfiles are committed), and check that CI's audit stays
clean. Prefer the standard library or an existing dependency.

## Security

Never commit secrets, put them in frontend code or browser storage, or log them. Read
[docs/SECURITY.md](docs/SECURITY.md) before touching the runtime API, approvals, tools or the relay.
