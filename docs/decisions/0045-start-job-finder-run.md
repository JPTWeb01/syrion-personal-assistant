# ADR-0045: Start a fresh Job Finder run on GitHub

**Status:** Accepted · **Date:** 2026-12-04 · **Builds on:** ADR-0021, ADR-0031

## Context
Part 8b-4. Job Finder's "Daily job search" workflow (`.github/workflows/daily.yml`) runs once a
morning in GitHub Actions and also accepts `workflow_dispatch`. When the owner wants fresh matches
later in the day, today they open GitHub and press "Run workflow". The roadmap asks for the same
start from Syrion, as an approved operation. Starting a run spends Job Finder's free AI quotas
(shared with the owner's other projects) and can't be taken back, so it needs a passkey, a limit
and no way for a page or the phone to aim it anywhere else.

## Decision
1. **One R2 card on the PC only.** The jobs agent gets `jobfinder.run` (R2, irreversible,
   `local_only`). The Jobs page shows "Start a fresh run" only on the PC, and only enabled when a
   GitHub token is set (`github_key` in `GET /api/jobs`). The page sends `{"type":"run"}` with no
   fields; the card's params are empty and its target is the recorded clone.
2. **The page chooses nothing.** The repository is `OWNER/REPO` from the clone's `origin`, which
   must be exactly `https://github.com/OWNER/REPO` (refused `not_github` otherwise, without
   quoting it). The workflow (`daily.yml`) and branch (`main`) are fixed in code. No inputs are
   passed, so the run uses Job Finder's own defaults.
3. **A fine-grained token in Credential Manager.** `syrion keys set github` stores it as
   `Syrion/github`, read with a hidden prompt like the cloud keys (ADR-0021). The owner makes it
   for the job-finder repository only, with only "Actions: Read and write", and an expiry. The
   runtime reads it only to put it in the request's `Authorization` header; it is never logged,
   stored elsewhere or sent to the page. `syrion keys remove github` deletes it and says how to
   revoke it on GitHub.
4. **No double starts, at most 3 a day.** Before dispatching, the tool asks GitHub whether a run of
   the workflow is queued or in progress, and refuses `run_going` if so. Each successful start
   writes a `jobfinder.run_started` audit event (repo and workflow only); if 3 were written in the
   last 24 hours (rolling, not per calendar day) the card is refused `run_limit`, checked at propose
   and again under a lock at execute.
5. **Only api.github.com, short codes only.** Requests go to `https://api.github.com` with no proxy
   from the environment, no redirects followed and a 15-second timeout. GitHub's answer becomes a
   short code (`github_key_rejected`, `github_forbidden`, `github_not_found`, `github_refused`,
   `github_error`, `github_timeout`, `github_offline`); GitHub's text and the token never reach the
   page or the logs.
6. **The page links to the run, then the owner loads.** After it starts, the page shows a link to
   the workflow's runs on github.com. The new matches still need their own approved
   `jobfinder.read` once the run has finished; nothing is read automatically.
7. **Nothing else changes.** No migration, no new dependency, no relay change, nothing in the brief
   and nothing on the phone. Job Finder itself is unchanged.

## Consequences
- Fresh matches without leaving Syrion, at the cost of one more secret on the PC.
- The run happens in GitHub Actions, outside Syrion's gateway, as before (THREAT_MODEL T-24).
- A token that expires gives `github_key_rejected` until a new one is set.
- The limit counts only starts made by Syrion; runs started on GitHub or by the cron aren't
  counted, but a running one still blocks a new start.
