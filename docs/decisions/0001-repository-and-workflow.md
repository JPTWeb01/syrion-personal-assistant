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
