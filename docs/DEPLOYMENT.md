# Syrion Deployment

**Status:** in use · **Last updated:** 2026-12-19

> **Hosting renewal:** the Hostinger plan expires on **2027-01-14** (§6). Without it, phone access
> stops; Syrion on the PC keeps working.

Syrion has three deployment targets, each kept separate so any of them can be moved without
rewriting the others.

| Target | What runs there |
|---|---|
| Owner's Windows PC | Runtime, local dashboard, Ollama, voice models, SQLite, integrations |
| Hostinger (or any PHP 8 host) | Static dashboard + PHP relay + MySQL |
| Cloud AI providers | Groq, Gemini (called by the runtime with approval) |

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

On a new host, check first: PHP 8.2 or later with `openssl`, `pdo_mysql`, `mbstring` and `json`, the
MySQL or MariaDB version, how often cron may run, and the request body size limit.

## 2. Remote dashboard and relay

**Domain:** `syrion.josepaulotimbang.com` ([ADR-0002](decisions/0002-untrusted-relay-outbound-polling.md),
[ADR-0010](decisions/0010-remote-dashboard-domain.md))

### Layout on the server

Verified from hPanel File Manager on 2026-11-28. The relay code follows the same pattern as the
portfolio's `portfolio-api/`: a sibling of `public_html`, outside the web root.

```
domains/josepaulotimbang.com/
├── portfolio-api/                ← portfolio backend (existing)
├── syrion-relay/                 ← Syrion PHP code, config, vendor (NOT web-accessible)
│   ├── src/
│   ├── config.php                ← DB credentials, outside the web root
│   └── vendor/
└── public_html/                  ← portfolio static site + devquiz/, wordpress/, api/
    └── syrion/                   ← subdomain document root
        ├── index.html, _next/…   ← static dashboard export
        ├── api/index.php         ← thin front controller → requires ../../../syrion-relay/src
        └── .htaccess             ← HTTPS, security headers, no directory listing, routing
```

> **Shared `public_html` (resolved 2026-11-28):** Hostinger puts subdomain folders inside the
> parent domain's `public_html`, which the portfolio's frontend deploy syncs with `rsync --delete`.
> That deploy used to protect only `/devquiz`, `/wordpress` and `/api`. Since josepaulotimbang.com
> commit `ce201dc` it may only delete inside top-level entries its own build produces, and it aborts
> after a dry run if anything else would be deleted. So `public_html/syrion/` is safe with no
> further change. The portfolio's backend deploy only writes to `public_html/api/` and
> `portfolio-api/`, so it never touches `syrion/` or `syrion-relay/`.

### Deploy pipeline (`.github/workflows/deploy-relay.yml`, ADR-0027)

Started by hand from the Actions tab (**Deploy relay → Run workflow**) on `main`; any other branch
is skipped. The job waits for the owner's approval of the `relay-production` environment.

1. Build and check the dashboard (format, lint, types, static export, no API keys in the bundle),
   run the runtime's relay tests, and the PHP relay's tests on PHP 8.4 with MariaDB 11.8.
2. Write the **release manifest** and the `.htaccess` files:
   `uv run python -m syrion_runtime.relay_client.release apps/dashboard/out --origin ORIGIN
   --commit SHA --manifest relay-manifest.json`.
3. Stage `out/` plus `api/index.php` and `api/.htaccess` as the docroot, and `src/`, `bin/`,
   `migrations/`, `composer.*` and `vendor/` (Composer, no dev packages) as the relay code.
4. Rsync the relay code to `syrion-relay/`, run `php bin/relay migrate`, then rsync the docroot to
   `public_html/syrion/`. SSH on port 65002, host key pinned, three tries each. `--delete` acts
   only inside those two folders; `config.php`, `.well-known/` and `.user.ini` are never removed.
5. Smoke test: `/api/health`, the CSP equal to the manifest's, HSTS and the other headers, plain
   HTTP redirected, and dotfiles, PHP and folders refused. Then every file is downloaded and
   hashed.
6. Publish `relay-manifest.json` on a new GitHub release marked latest. The runtime's integrity
   monitor reads it from there (THREAT_MODEL T-03), so the repository's releases must be public.
   Any other release, such as a version like `v1.0.0`, must be created with "Set as the latest
   release" unticked. Otherwise the check finds no manifest, the site counts as
   unverified, and phones can deny and stop but not approve or resume until the next deploy.

Secrets in the `relay-production` environment only: `SSH_HOST`, `SSH_USER`, `SSH_KEY` (a key used
for nothing else), `SSH_KNOWN_HOSTS` (the host's key line from `ssh-keyscan -p 65002`, checked
against hPanel) and `DEPLOY_PATH` (the folder holding `public_html/` and `syrion-relay/`, for
example `domains/josepaulotimbang.com`). The environment should allow only `main` and require the
owner's review.

### Site integrity at the PC

While the relay is enabled the runtime checks the site against the latest release every 15
minutes. `syrion relay check` runs one check now. `syrion relay status` shows whether phones may
approve high-risk requests, and `syrion relay r2 allow|deny` changes it. While the site is
unverified, phones can deny and stop but not approve or resume, and the PC's dashboard warns.

### Cron

- Every 5 minutes (or Hostinger's shortest interval): `php syrion-relay/bin/relay purge`, which
  deletes expired envelopes, status snapshots, challenges and sessions, and rate-limit counters
  older than a day.
- Daily: `php syrion-relay/bin/relay status` for row counts.

### First setup

Copy `config.example.php` to `syrion-relay/config.php` and fill in the database, origin, RP ID and
a fresh `address_key`. Run `bin/relay migrate`, then `bin/relay token HASH` with the SHA-256 of the
device token the runtime generates. The token itself never leaves the PC.
[services/relay/README.md](../services/relay/README.md) lists every route, limit and error.

## 3. Local runtime

### Development setup

```powershell
# Runtime
cd services/runtime
uv python install 3.13
uv sync
uv run syrion-runtime --dev          # binds 127.0.0.1 only

# Dashboard, from the repository root
npm ci                               # installs and links both workspaces
npm run dashboard:dev                # or dashboard:build, served by the runtime
```

Run `npm ci` from the repository root, not inside `apps/dashboard`. The repository is an npm
workspace: installing in the dashboard folder skips the link to `packages/contracts`, and the
build then fails to type check with "Cannot find module '@syrion/contracts/runtime'".

### Setting up a PC

```powershell
cd services/runtime
uv sync
uv run syrion setup                  # --yes takes every default, for scripts
```

`syrion setup` (ADR-0060) goes through the install one question at a time: Python and Git; on a PC
with no Syrion data yet, a backup file to restore, or else a settings file to import (Enter to
start fresh); building the
dashboard if it is missing; pulling the Ollama models it lacks (or how to install Ollama); voice
(optional); the backup folder; start at sign-in, and starting Syrion now; a passkey code when there
is none. It ends with `syrion doctor`. Each step skips what is already done, so run it again any
time, for example after an update.

### Starting at sign-in

`uv run syrion startup on` adds three shortcuts to your own Windows profile: Syrion's runtime with
no window (`syrion-background`, logging to `runtime.log` in the data folder), its tray icon, and
**Start > Syrion**, which opens Chat in its own Chrome or Edge window. `syrion startup show` lists
them and `syrion startup off` removes them. They appear under Settings > Apps > Startup.

To run or close Syrion without a window:

```powershell
uv run syrion runtime start          # also: quit, restart, status
```

`syrion runtime quit` closes Syrion cleanly, wherever it was started from. It is not the
emergency stop (`syrion stop`), which keeps Syrion running and refuses every action. If the
repository moves, run `syrion startup on` again.

### Checking the install

```powershell
cd services/runtime
uv run syrion doctor                 # add --json for scripts
```

`syrion doctor` (ADR-0055) checks, read-only, everything Syrion needs: Python 3.13, Git, the data
folder, the database and its revision, the audit chain, the emergency stop, backups, old
pre-migration database copies, Ollama and its models, the dashboard build and voice. Each `FAIL`
or `WARN` line is followed by the command that fixes it. It exits 1 if anything fails. Run it
after installing, after an upgrade and after restoring a backup.

### Updating

```powershell
cd services/runtime
uv run syrion update --check         # only shows what is new
uv run syrion update                 # --yes to skip the question
```

`syrion update` (ADR-0062) gets the latest code from the branch your copy follows on GitHub
(normally `main`). It first checks that you have no changed files and no commits of your own,
lists the new changes and what it will do, and asks. Then it makes a backup, closes Syrion if it
is running, gets the code, runs `uv sync` and rebuilds the dashboard only when those changed,
starts Syrion again and ends with `syrion doctor`. The tray picks up the new version at your next
sign-in.

If a step fails, it stops, leaves Syrion closed and prints the way back. Fix the problem and run
the update again with `uv run --no-sync syrion update`: it finishes the steps it skipped and
reuses the same backup. `--no-sync` stops `uv run` from updating the packages itself first, which
fails while a Syrion program, such as the tray, is open.

**By hand** (the upgrade guide, for when the command can't run). In the repository:

1. `cd services\runtime`, `uv run syrion backup create`, then `uv run syrion runtime quit`.
   Close Syrion before getting the code: afterwards a plain `uv run` may try to replace programs
   that are in use. If you already have the new code, use `uv run --no-sync syrion runtime quit`.
2. At the repository root: `git switch main` and `git pull --ff-only`.
3. In `services\runtime`: `uv sync`. If `uv sync` says `syrion.exe` is in use, close the tray
   icon and any other `syrion` window, then run it again.
4. If anything under `apps/dashboard` or `packages` changed, at the repository root: `npm ci`
   and `npm run dashboard:build`.
5. In `services\runtime`: `uv run syrion runtime start`, then `uv run syrion doctor`.

**Going back:** close Syrion and the tray. At the repository root, `git reset --keep COMMIT` (the
commit you had, which `syrion update` prints, or `git reflog` shows), then in `services\runtime`,
`uv sync` and `uv run syrion runtime start`. If Syrion won't start because the newer version
upgraded the database, run `uv run syrion backup restore NAME` with the backup made before the update.

### Production-like setup on the owner's PC

Steps 1, 2 and 4, the separate Windows account, are optional and not in use on the owner's PC:
Syrion runs there as the owner (audit finding F-01, still the owner's to decide).

1. Add the folders file tools may read with `uv run syrion roots add PATH` (step 7), then run
   `scripts\windows\Set-SyrionAccess.ps1` (ADR-0017). Without switches it only shows the plan.
   With `-Apply`, in an administrator PowerShell, it creates the standard account `syrion-runtime`
   and moves the data to `%ProgramData%\Syrion`, open only to SYSTEM, Administrators, the owner and
   that account. It sets `SYRION_DATA_DIR` for the machine, and gives the account read access to
   each PRIVATE root and an explicit deny on each RESTRICTED one. Run `-Apply` again after
   changing roots, and `-Verify` to check.
2. The script gives the account read access only, so under it Syrion could not save or edit notes
   in the vault (ADR-0030) until the account also gets Modify on the vault folder. The script
   does not do that yet.
3. Store API keys in Credential Manager as the account that runs the runtime:
   `uv run syrion keys set groq` and `uv run syrion keys set gemini` (ADR-0021). Keys set as the
   owner must be set again as `syrion-runtime` after `-Apply`. To stay free:
   - Groq: create the key at console.groq.com and keep no card under Settings, Billing.
   - Gemini: create the key in AI Studio in a Google Cloud project with no billing account.
     Google may use free-tier content, so Syrion never sends PRIVATE content to it.
   - Optional, for "Start a fresh run" on the Jobs page (ADR-0045): `uv run syrion keys set
     github` with a fine-grained token for the job-finder repository only, with only "Actions:
     Read and write" and an expiry.
   - `uv run syrion cloud limits` shows each model's daily limits, a tenth below the free tier's,
     and what was used in the last 24 hours. Change them with `syrion cloud limits set`
     (ADR-0023). They are kept in the runtime's database, so after `-Apply` run it as
     `syrion-runtime`.
4. Register a Task Scheduler task that runs the runtime as `syrion-runtime` at logon, restarts on
   failure, and stops when the owner logs off. Run `syrion startup off` first, so the runtime
   does not also start as the owner (keep the tray: `syrion startup on`, then delete
   `Startup\Syrion.lnk`).
5. Ollama stays bound to `127.0.0.1:11434`. Set `OLLAMA_MAX_LOADED_MODELS=1` and a short
   `OLLAMA_KEEP_ALIVE`.
6. Pair the owner's devices on the local dashboard (passkeys + E2E keys).
7. Allow the folders file tools may read with `uv run syrion roots add PATH`, and mark folders
   inside them that must never be read with `--restricted`. The runtime data directory can't be
   a root. Run this as the owner at the PC; no dashboard page or agent can change roots.
8. Optional, so Chat can answer questions about your own projects and stack (ADR-0054): set the
   folder holding your repositories with `uv run syrion projects set PATH`, give each project
   note in `03_Projects` a `repo: FolderName` line in its frontmatter, then turn the switch on with a passkey in
   Settings → Chat search → Code projects, or `uv run syrion search on code` at the PC.
   `uv run syrion search status` shows how many code project files are indexed.
9. Optional, so "open VS Code", "open YouTube" or "open budget" in Chat or Hands-free opens an
   app, website, document or folder
   (ADR-0056, ADR-0057): on this PC's dashboard go to Macro settings. Search the Start menu
   and press "Add with passkey", or paste a program's path (File Explorer, right-click, "Copy
   as path"), or a document's or folder's path, or type a website's name and address. Pick the browser websites open in under
   "Open websites in". Remove takes one off. At the PC the same works with
   `uv run syrion apps add|add-site|add-file|list|remove|find|browser`. Only listed entries open, only
   from the dashboard on this PC, never from the phone.
10. Optional, so saying "Syrion" near the PC opens Chat in its own window with Hands-free on
   (ADR-0058): set up voice first (`uv run syrion voice setup`), then turn on Settings → Wake by
   voice with a passkey, or run `uv run syrion voice wake on` at the PC. While it is on the
   runtime keeps Windows' default microphone open. `uv run syrion voice wake status` shows it;
   `uv run syrion voice wake off` or the Turn off button stops it.
11. Voice on the paired phone (ADR-0059) needs voice set up on the PC (step above) and the relay
   site deployed again after updating (Actions → Deploy relay → Run workflow on `main`), so the
   phone gets the new page. Restart Syrion on the PC too. The phone's Talk, Read aloud and
   Hands-free then use its own microphone and speaker; Settings on the phone has the Voice choices.

### Data directory

```
%ProgramData%\Syrion\                (SYRION_DATA_DIR; ACL: SYSTEM, Administrators, owner, syrion-runtime)
├── syrion.db                         SQLite: state, approvals, audit, Chat search index
├── note-backups/                     copies of notes before Syrion edits them (ADR-0030)
└── logs/                             redacted logs
```

## 4. Backup and restore

**Built (Phase 10a, ADR-0052).**

- **What is backed up:** a checked snapshot of `syrion.db` (approvals, audit log, chats, search
  index, sources, roots, settings, passkeys' public keys, paired devices), in one zip with a
  manifest. Sign-in sessions and one-time codes are left out. API keys, the GitHub token, the
  relay token and devices' envelope keys are in Credential Manager and never in a backup. Notes
  are not copied: they are the owner's vault.
- **Not encrypted.** The owner chose plain backups. Anyone who can read the folder can read the
  chats and audit log in it, so keep the drive safe. The folder is limited to the owner's Windows
  account, SYSTEM and Administrators, and no file tool may read it.
- **Where:** a folder the owner chooses at the PC, for example a second drive:

  1. Open a terminal in `services\runtime`.
  2. Run `uv run syrion backup set H:\Syrion-backups`. It prints `Backup folder set:` and the
     folder; the folder is made if missing and its permissions are replaced.
  3. Run `uv run syrion backup create`. It prints `Backup made:` and the new file's path.
  4. Run `uv run syrion backup verify NAME` with that file's name (or its full path). It prints
     `Backup OK:`.
  5. Restart Syrion. Settings → Backups shows the folder and the newest backup.

- **When:** once a day while Syrion runs (it looks every 10 minutes). The newest 14 daily backups
  are kept; backups made by hand are never deleted. Settings warns when the newest is over 3
  days old or the last one failed.
- **Restore** (same PC or a new one): close Syrion (`uv run syrion runtime quit`), run
  `uv run syrion backup restore NAME` and type `RESTORE`. The backup is checked first; the
  current database is moved to `syrion.db.before-restore-<time>`, the backup's is put in place
  and upgraded. Then start Syrion, enroll a passkey if this is a new PC, and set API keys
  (`syrion keys set`) and the relay (`syrion relay setup`) up again. On a new PC, `syrion setup`
  offers the restore itself.
- **Not proven yet:** restoring on a different PC. The second-PC test is postponed
  ([ROADMAP.md](ROADMAP.md), Phase 10).

### Settings only

```powershell
uv run syrion config export H:\Syrion-backups\syrion-config.json
uv run syrion config import H:\Syrion-backups\syrion-config.json
```

`syrion config export` (ADR-0061) writes the settings chosen with `syrion` commands to a JSON
file you can read: the vault, Job Finder, projects and backup folders, the roots, the sources
that are on, the apps list and its browser, cloud limits you changed, the relay's address and
wake by voice. It holds no secrets and none of your data. Keep it with your backups anyway: it
names your folders.

`syrion config import` shows each change (`+`) and what is already so (`=`), asks, then makes the
changes the way the matching `syrion` command would. It never removes or turns anything off, so
running it twice changes nothing. Afterwards, set again by hand what the file can't carry: API
keys (`syrion keys set`), the relay token (`syrion relay setup`), a passkey, paired devices, and
the Chat search and Morning brief switches and websites, which need your passkey. Import lists
those last three for you.

## 5. Portability

| To move… | Do this | Code changes |
|---|---|---|
| Relay to another PHP host | Copy `syrion-relay/` + static files, import the MySQL schema, update DNS and runtime config | None |
| Relay to a VPS or edge platform | Re-implement the relay contract (`packages/contracts`) or run the PHP relay there | Relay only; the runtime and dashboard are unchanged |
| Runtime to another Windows PC | Install, `syrion setup` (it offers the restore and a passkey code), re-pair devices, re-enter API keys (§4) | None |
| Settings only, to a fresh PC | `syrion config export`, then `syrion config import` there or in `syrion setup` (§4) | None |
| AI provider | Add an adapter behind the router interface | Adapter only |

The relay is plain PHP + PDO with portable SQL, so it runs on any PHP 8 host. The dashboard is
static files and runs anywhere.

## 6. Hosting renewal

The Hostinger plan expires on **2027-01-14**. Before then, the owner renews it or moves the relay to
another PHP host (§5). If it lapses, phones can't reach Syrion; Chat, voice, agents and backups on
the PC don't need the relay. The owner's websites on the same plan are affected too.
