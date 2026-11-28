# Syrion Deployment

**Status:** Phase 0 proposal · **Last updated:** 2026-11-28

Syrion has three deployment targets, each kept separate so any of them can be moved without
rewriting the others.

| Target | What runs there | Phase |
|---|---|---|
| Owner's Windows PC | Runtime, local dashboard, Ollama, SQLite, integrations | 1–3 |
| Hostinger (or any PHP 8 host) | Static dashboard + PHP relay + MySQL | 5 |
| Cloud AI providers | Groq, Gemini (called by the runtime with approval) | 4 |

---

## 1. Hosting constraints (Hostinger Premium shared)

Confirmed from the owner's existing deployments (josepaulotimbang.com, mycuddlycub.ca,
pamangan.com):

- **Available:** static files, PHP 8.x selectable per site, MySQL, SSH (port 65002), cron,
  LiteSpeed, SSL, CDN, subdomains.
- **Not available:** Node.js applications, long-running Python services, Docker, PostgreSQL,
  persistent WebSockets, GPU.
- **Shared:** 1 CPU core, 2 GB RAM, 40 entry processes, 80 processes, across five live sites.
- **Backups:** weekly; manual backups are locked on this plan.
- **Plan expiry:** 2027-01-14.

**Never deployed to Hostinger:** Ollama, models, agents, background workers, the runtime, any
private data in plaintext.

To verify when Phase 5 starts: the PHP version and extensions available to the new subdomain
(`sodium`, `openssl`, `pdo_mysql`, `json`), MySQL version, cron frequency limits, and request body
size limits.

## 2. Remote dashboard and relay (Phase 5)

**Domain:** `syrion.josepaulotimbang.com` ([ADR-0002](decisions/0002-untrusted-relay-outbound-polling.md),
[ADR-0010](decisions/0010-remote-dashboard-domain.md))

### Layout on the server

```
/home/<user>/
├── syrion-relay/                 ← PHP code, config, vendor (NOT web-accessible)
│   ├── src/
│   ├── config.php                ← DB credentials, read from outside the web root
│   └── vendor/
└── domains/josepaulotimbang.com/public_html/
    └── syrion/                   ← subdomain document root
        ├── index.html, _next/…   ← static dashboard export
        ├── api/index.php         ← thin front controller → requires ../../../../syrion-relay/src
        └── .htaccess             ← HTTPS, security headers, no directory listing, routing
```

> **Important (verified 2026-11-28):** Hostinger places subdomain folders inside the parent
> domain's `public_html`. josepaulotimbang.com's `deploy-frontend.yml` runs `rsync --delete` into
> that `public_html`, excluding only `/devquiz`, `/wordpress` and `/api`, and `deploy-backend.yml`
> also uses `rsync --delete`. **Before the first Syrion deploy, add `--exclude=/syrion` to those
> workflows** (and check the backend's `WEB_PATH`), or the next portfolio deploy will wipe Syrion.
> The same lesson applied to `cms.mycuddlycub.ca`. Alternatively, set the subdomain's document root
> outside `public_html` if hPanel allows it.

### Deploy pipeline (GitHub Actions, on `main`)

1. Build the dashboard (`next build` with static export) and run the tests.
2. Generate a **release manifest** (SHA-256 of every static file). It is published with the GitHub
   release and bundled into the runtime for the integrity monitor (THREAT_MODEL T-03).
3. Rsync static files to `public_html/syrion/` and relay code to `syrion-relay/` over SSH on port
   65002 (retry on the known intermittent SSH timeouts).
4. Run pending relay migrations (`php syrion-relay/bin/migrate`).
5. Smoke test: `/api/health`, security headers present.

Secrets (`SSH_HOST`, `SSH_PORT`, `SSH_USER`, `SSH_KEY`, `DEPLOY_PATH`) are available only to the
deploy job on `main`, through a protected GitHub environment.

### Cron

- Every 5 minutes: delete expired envelopes and sessions.
- Daily: prune rate-limit counters; report relay table sizes.

## 3. Local runtime (Phases 1–3, installer in Phase 10)

### Development setup

```powershell
# Runtime
cd services/runtime
uv python install 3.13
uv sync
uv run syrion-runtime --dev          # binds 127.0.0.1 only

# Dashboard
cd apps/dashboard
npm ci
npm run dev
```

### Production-like setup on the owner's PC

1. Create a standard Windows account `syrion-runtime`, with no admin rights.
2. Grant it NTFS read (and, where approved, write) permission only on configured folders: the
   Obsidian vault subfolders and the runtime data directory.
3. Store API keys in Credential Manager under that account (setup wizard).
4. Register a Task Scheduler task that runs the runtime as `syrion-runtime` at logon, restarts on
   failure, and stops when the owner logs off.
5. Ollama stays bound to `127.0.0.1:11434`. Set `OLLAMA_MAX_LOADED_MODELS=1` and a short
   `OLLAMA_KEEP_ALIVE`.
6. Pair the owner's devices on the local dashboard (passkeys + E2E keys).

### Data directory

```
%ProgramData%\Syrion\                (or a configurable path; ACL: syrion-runtime + owner)
├── syrion.db                         SQLite: state, approvals, audit
├── index/                            vector index (Phase 6)
├── backups/                          encrypted backups
└── logs/                             redacted logs
```

## 4. Backup and restore

- Encrypted backup archives (SQLite snapshot, index, settings; never secrets or passkeys), with a
  key derived from a recovery passphrase the owner keeps offline.
- Destinations the owner chooses (for example a second drive such as `H:`, or cloud storage),
  set up as an approved, scheduled operation.
- `syrion backup verify` and a restore test are part of the Phase 10 release checklist.

## 5. Portability

| To move… | Do this | Code changes |
|---|---|---|
| Relay to another PHP host | Copy `syrion-relay/` + static files, import the MySQL schema, update DNS and runtime config | None |
| Relay to a VPS or edge platform | Re-implement the relay contract (`packages/contracts`) or run the PHP relay there | Relay only; the runtime and dashboard are unchanged |
| Runtime to another Windows PC | Run the installer, restore the backup, re-pair devices, re-enter API keys | None |
| AI provider | Add an adapter behind the router interface | Adapter only |

The relay is plain PHP + PDO with portable SQL, so it runs on any PHP 8 host. The dashboard is
static files and runs anywhere.

## 6. Hosting decision pending

The Hostinger plan expires on **2027-01-14**, likely around the time Phase 5 begins. Before
starting Phase 5, the owner should decide whether to renew Hostinger or move the relay elsewhere.
Both are supported.
