# ADR-0001: Own repository, monorepo, trunk-based workflow

**Status:** Accepted · **Date:** 2026-11-28

## Context
The Syrion folder sat inside the pamangan.com repository, because `git-project/` was itself that
repo. Syrion has several components (dashboard, runtime, relay, contracts) that change together.

## Decision
- On 2026-11-28 `git-project/` became a plain folder: the pamangan repo moved to
  `git-project/pamangan/`, and Syrion got its own repository (planned remote: private
  `JPTWeb01/syrion-personal-assistant`).
- One monorepo for all Syrion components.
- Trunk-based: `main` only, with short-lived `feat/`, `fix/`, `security/` and `docs/` branches and
  pull requests. No permanent `develop` branch.
- Conventional Commits, Semantic Versioning, GitHub Actions with least-privilege permissions,
  branch protection on `main`.

## Consequences
- Atomic changes across dashboard, runtime and contracts.
- One developer means self-review. It is documented as not independent peer review.
- `gh` is not installed, so branch protection is configured and CI status checked in the GitHub UI.
- **Update 2026-11-28:** the repository is private on a free personal account. GitHub saves the
  `protect-main` ruleset (pull request required, linear history, no force pushes or deletion) but
  does not enforce it without a paid plan. Making the repository public to get enforcement was
  rejected, because the docs describe the home setup and hosting layout. `main` is protected by the
  workflow in [CONTRIBUTING.md](../../CONTRIBUTING.md) and by CI on every pull request; the
  ruleset takes effect automatically if the plan changes.
- **Update 2026-12-04:** CI on every pull request still guards `main`, but a pull request that
  changes only the dashboard, `docs/` or top-level Markdown skips the pytest steps, which never read
  those files. Everything else runs, and pushes to `main` run every test. See "What CI checks" in
  CONTRIBUTING.md.
