# ADR-0027: Deploy the relay by hand from main, check the served site against the GitHub release, and keep high-risk approvals on the PC

**Status:** Accepted · **Date:** 2026-11-30

## Context
Phase 5c finished the browser side of the relay (ADR-0026). The phone runs whatever JavaScript
Hostinger serves, so a changed file on the server could show one operation and have the passkey
sign another (THREAT_MODEL T-03). The runtime only executes operations it proposed and checks
every signature itself, but the owner still needs to know the page they approve on is the one
that was deployed. Hostinger is shared hosting with Apache-style `.htaccess` (LiteSpeed), PHP 8.2,
MariaDB 11.8 and SSH on port 65002.

## Decision
- **Deploy** (`.github/workflows/deploy-relay.yml`): started by hand (`workflow_dispatch`), from
  `main` only, and only after the owner approves the `relay-production` environment, which holds
  the SSH secrets. It builds and checks the dashboard, runs the runtime's relay tests and the PHP
  relay's tests on PHP 8.2 with MariaDB 11.8, installs Composer packages without dev
  dependencies, and writes the manifest and the `.htaccess` files. It uploads with `rsync` over
  SSH on port 65002 with the host key pinned from a secret: first `syrion-relay/`, then
  `php bin/relay migrate`, then `public_html/syrion/`. `--delete` acts only inside those two
  folders and never removes `config.php`, `.well-known/` or `.user.ini`. A smoke test checks
  `/api/health`, the headers, the HTTP redirect and that dotfiles, PHP and folders are refused, then
  downloads every file and compares it with the manifest.
- **The release manifest** (`relay_client/release.py`): version, commit, origin, the page CSP and
  the SHA-256 of every file served (the `.htaccess` files excluded). Paths are checked: no dotfile,
  no `..`, nothing Apache would interpret. Only after the smoke test passes does the deploy publish
  it as `relay-manifest.json` on a new GitHub release marked latest. The manifest therefore never
  comes from Hostinger.
- **`.htaccess` at build time:** HTTPS only, redirecting to the configured origin (never the
  request's `Host`), HSTS, `nosniff`, `Referrer-Policy: no-referrer`, `X-Frame-Options: DENY`,
  COOP and the `Permissions-Policy`. No directory listing or MultiViews, dotfiles and PHP refused
  outside `api/`, `no-cache` for HTML and RSC files, and immutable caching under `_next/static`.
  Apache can't vary a header per file, so one CSP covers every page: the union of every page's
  inline-script hashes, with `connect-src 'self'` and `'none'` for everything else.
  `api/.htaccess` sends every request to `index.php`, refuses plain HTTP outright and replaces
  the CSP with `default-src 'none'; frame-ancestors 'none'`.
- **Integrity monitor** (`relay_client/integrity.py`): while the relay is enabled the runtime
  downloads the latest manifest from GitHub, then every listed file from the site. It checks each
  hash, a 200 answer with no redirect, and that every page carries the manifest's CSP. It does this
  every 15 minutes, and 2 minutes after a failed check. States are `unchecked`, `ok`, `mismatch`
  and `unavailable`. Only an `ok` that is at most 35 minutes old counts as verified. Each change of
  state is one `relay.site_checked` audit event. The local dashboard's home shows a warning on a
  mismatch or an unavailable site (`GET /api/relay/site`), and `syrion relay check` runs one check
  on demand.
- **Refusals while unverified:** the dispatcher refuses `approvals.options`, `approvals.approve`,
  `stop.resume.options` and `stop.resume` with `site_unverified`, including before the first check
  passes. Deny, stop, listing, chat and status still work, since they only take authority away or
  reveal nothing new. The phone says why.
- **High-risk (R2) approvals stay on the PC by default.** A phone gets `local_only` for any R2
  item, sees "Approve this on your PC" instead of the passkey button, and can still deny.
  `syrion relay r2 allow|deny` changes this, only at the PC, and each change is audited
  (`relay.remote_high_risk`). Every refusal is audited as `relay.refused` with actor
  `relay:<device>`.
- MariaDB 11.8 joins the relay's CI matrix, since it is what the host runs.

## Alternatives
- **Deploy on every push to main:** a merge would change what the phone runs with no one watching.
  Rejected; deploying is a decision.
- **Fetch the manifest from Hostinger:** whoever can change the files can change the manifest.
  Rejected.
- **Bundle the manifest into the runtime:** every deploy would need a runtime update. The GitHub
  release is just as independent of Hostinger. Rejected.
- **Subresource Integrity on the scripts:** the HTML that would carry the hashes comes from the
  same server. It adds nothing against T-03 here. Not adopted.
- **A CSP per page from PHP:** every page would go through PHP on shared hosting. One union CSP
  allows only scripts the build produced. Rejected.

## Consequences
- The check runs from the PC. A server that sends altered files only to the phone's browser looks
  fine from here. Keeping R2 on the PC limits what such an attacker can get signed. T-03 stays at
  **M** until Phase 5's reassessment (packaged PWA or native shell).
- A deploy makes the site briefly differ from the latest release, until the release is published.
  The 2-minute retry clears it. A deploy that fails after uploading leaves the PC warning until
  the next good deploy, which is correct.
- The manifest URL uses GitHub's "latest release". The repository or its releases must be public
  for the runtime to read it, and no other kind of release may be marked latest. When the
  installer gets releases (Phase 10), this needs another look.
- By default the phone can't approve cloud chat messages, because each is an R2 card (ADR-0022).
  The owner allows that with `syrion relay r2 allow`.

Builds on ADR-0024, ADR-0025 and ADR-0026.
