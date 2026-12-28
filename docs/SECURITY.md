# Syrion Security Architecture

**Status:** in force, audited 2026-12-05 ([audit](audits/2026-12-05-security-audit.md)) · **Last updated:** 2026-12-19

Security is a foundation, not a feature. This document defines how Syrion decides what may happen.
Threats and residual risks are analysed in [THREAT_MODEL.md](THREAT_MODEL.md).

> **Reporting a vulnerability:** this is a private personal project. Report issues privately to the
> repository owner; do not open a public issue.

---

## 1. Principles

1. **Deny by default.** No operation runs unless a valid approval exists for exactly that operation.
2. **Humans authorize; models propose.** No model, agent, subagent, plugin, tool, document or relay
   message can authorize an operation.
3. **One approval, one operation.** Approvals are explicit, authenticated, one-time, scope-limited,
   time-limited, atomically consumed and audited. No standing, blanket or permanent permissions,
   with one narrow exception: Chat search (ADR-0033) may read the sources the owner switched on,
   for 90 days at a time, to answer the owner's own messages. It can't write, send or run anything.
   A second: Chat opens an app, website, document or folder the owner listed at the PC (with
   `syrion apps` or in Macro settings with a passkey) when the owner's own message is "open"
   and its name (ADR-0056, ADR-0057). It launches only that program, that address in the chosen
   browser, or that document (never a type that runs code) or folder, with no other arguments,
   never from the phone or during an emergency stop, and every open is audited.
4. **Authorization happens on the PC.** The Hostinger relay is an untrusted courier.
5. **Defense in depth.** OS permissions, path policy, schema validation, gateway checks and audit
   each work on their own.
6. **Local-first data.** Nothing leaves the PC for a cloud provider without per-request consent.

## 2. Conversation vs. agent operations

| Activity | Approval needed? |
|---|---|
| Owner chats with a **local** model; nothing is read or sent anywhere | No |
| Owner's message would be sent to **Groq or Gemini** | **Yes**: cloud transmission card |
| Chat searches the notes, past chats, Job Finder or code projects the owner switched on in Settings → Chat search, to answer the owner's message (ADR-0033) | No per message: a standing switch, off by default, turned on with a passkey on the PC, lasting 90 days, every search audited |
| Owner's own message is "open" and the name of an app, website, document or folder they listed at the PC with `syrion apps` or in Macro settings with a passkey (ADR-0056, ADR-0057) | No: the list is the approval; at the PC only, not during an emergency stop, every open audited |
| An agent proposes **any** tool use: reading or searching files or notes, web access, writes, deletes, commands, installs, config changes, messages, publishing, external APIs | **Yes**: operation card |

Read-only operations are not exempt. Reading a file is a tool call, and every tool call needs an
approval.

## 3. The Permission Gateway

The gateway is a separate package inside the runtime. Agents cannot import tool executors; they can
only submit an `OperationRequest` to the gateway.

### 3.1 OperationRequest

| Field | Example |
|---|---|
| `agent_id` | `research` |
| `tool` / `action` | `obsidian.read_note` |
| `target` | `C:\Vault\04_Projects\syrion.md` (canonicalized) |
| `params` | `{ "max_bytes": 65536 }` |
| `scope` | `read` · a single file |
| `data_read` | Contents of that file, classification PRIVATE |
| `data_written_or_sent` | None |
| `destination` | Local only |
| `expected_result` | Note text returned to the agent |
| `risks` | Note content enters the model context |
| `reversible` | Yes (read-only) |
| `risk_tier` | R0 (see §3.4) |
| `created_at` / `expires_at` | Now / now + 5 minutes (UTC, whole seconds) |
| `nonce` | 128-bit random value |
| `provenance` | Conversation ID; documents read before this proposal |
| `schema_version` | 1 |

The request is serialized with the **JSON Canonicalization Scheme (RFC 8785)**. Its SHA-256 hash is
the operation's identity ([ADR-0011](decisions/0011-operation-canonicalization.md)). The WebAuthn
challenge is the bundle hash of the operations being approved (§3.2).

- The agent submits a proposal with the descriptive fields only. The **gateway** adds
  `schema_version`, `risk_tier` and `reversible` (declared by the tool), the timestamps and the
  nonce, so an agent cannot lower a tier or extend an expiry.
- Values are strings, integers within ±(2^53 − 1), booleans, null, lists and objects, at most 8
  levels deep. **Decimal numbers are refused.**
- Text may not contain bidirectional controls or invisible separators. Single-line fields (target,
  identifiers) refuse all control characters.
- Expiry defaults to 5 minutes and can never exceed 15. A canonical operation is at most 64 KiB.
- Agent IDs match exactly. A subagent has its own ID (`research.web-1`) and never inherits its
  parent's approvals.

### 3.2 Approval lifecycle

```
proposed ──► pending ──► approved ──► consumed ──► executed / failed
                │            │
                ├─► denied   ├─► expired (TTL passed before consumption)
                └─► cancelled (emergency stop, owner cancel, superseded)
```

- "proposed" is validation inside the gateway. A proposal that fails is never stored, so records
  start at `pending`.
- The same transition table is enforced by a **database trigger**, and stored operations cannot be
  updated or deleted, so neither a bug nor a direct SQL write can skip a step or alter what was
  approved.

- **Approve:** the owner's passkey, with user verification, signs the **bundle hash** of the
  selected operations: the SHA-256 of their sorted hashes under the `syrion.approval-bundle` tag
  ([ADR-0004](decisions/0004-passkey-signed-approvals.md), amended). One operation is a bundle of
  one. The runtime rebuilds the bundle from its own records, then verifies the assertion against its
  locally registered public key, the RP ID, the origin, the signature counter and that challenge.
  In the same `BEGIN IMMEDIATE` transaction it checks that every item is still pending, unexpired
  and has the shown hash, advances the counter conditionally and marks every item approved. Any
  refusal rolls all of it back and is audited (`approval.refused`) for each item.
- **Deny:** needs the dashboard session only, since it can only remove authority. The reason is
  plain text of at most 256 characters.
- **Consume:** one SQLite transaction (`BEGIN IMMEDIATE`) does
  `UPDATE approvals SET status='consumed' WHERE id=? AND status='approved' AND expires_at > now
  AND operation_hash=? AND agent_id=?`. Exactly one row must change, or nothing runs. This rules
  out replay and double use. In the same transaction the stored bytes are re-hashed and re-parsed;
  a mismatch rolls back, cancels the approval and raises an integrity error.
- **Execute:** the tool receives the **frozen, approved operation**, not arguments supplied again by
  the agent.
- **Material change → new approval.** A different file, destination, provider, payload, parameter
  or agent produces a different hash.

### 3.3 Approval cards

Every card shows all twelve required fields: agent, action, target, parameters, scope, data read,
data written or sent, destination, expected result, risks, reversibility, and expiry. It also shows
provenance, meaning what the agent read before proposing this operation, so injected instructions
are easier to spot.

**Multi-item cards** ([ADR-0006](decisions/0006-multi-item-approval-cards.md)): one card may list
several **exact** operations from the **same agent**, such as reading three specific files. Rules:

- Every item is shown in full, with its own hash, approval record and expiry.
- The owner can deselect any item. The signature covers the hash of the list of selected items, so
  it cannot be reused for a larger, smaller or different selection.
- At most 10 items per card, each listed once. Approval is all or nothing.
- No wildcards, patterns, "all files in…", or "and future…".
- **High-risk (R2) operations always get a card of their own.**

The runtime enforces every rule above (same agent, R2 alone, the limit, exact hashes); the
dashboard only groups the cards to match.

### 3.4 Risk tiers

| Tier | Examples | Extra rules |
|---|---|---|
| R0 Read | Read or search an allowlisted file or note; local status queries | Standard card |
| R1 Reversible change | Create a new file; edit with a backup; add a task | Shows a diff and the backup location |
| R2 High risk | Delete; overwrite without backup; run a command; install; change config; send a message; publish; transmit to a cloud AI; external API writes | Card of its own, never batched; can be marked **local-only**, meaning it can be approved only from the local dashboard ([THREAT_MODEL T-03](THREAT_MODEL.md)) |

### 3.5 Subagents and agents

Subagents use the same gateway with their own `agent_id`. An approval is bound to one agent: an
approval for agent A is invalid for agent B, or for A's subagent. Agents cannot read each other's
memory or results unless that transfer is itself an approved operation.

Since Phase 7 (ADR-0036) every agent is listed in a registry with the only tools it may propose.
The gateway refuses a proposal from an unknown agent, or for a tool outside its allowlist
(`not_allowed`), and checks again before an approved operation runs. Refusals are audited. A
subagent is unknown until it is registered with its own allowlist. The morning brief's allowlist is
empty: it proposes nothing and only reads, under standing switches like Chat search's (passkey at
the PC, 90 days, off at once), Job Finder's last fetched results, the names in `00_Inbox/Mobile`
and each project note's next step. Since Part 7b (ADR-0037) a Deadlines switch also lets it read
the dates and names in `02_Areas/Renewals.md`: amounts, currency and runs of four or more digits
are cut out on the PC before a line is shown or sent to a phone, and reminders are a Home banner
from the same brief, with no timer or push. LangGraph runs agent workflows under the gateway, with
LangSmith tracing forced off and its keys removed from the process.

## 4. Tool registry

- Allowlist only. Each tool declares: parameter JSON Schema, risk tier, data classes touched,
  reversibility, side effects, and the allowlisted roots or hosts it may use.
- Parameters are validated before a card is shown and again before execution.
- **Opening apps (ADR-0056)** is not a tool a model can call. The runtime matches the owner's own
  message against a fixed pattern before any model sees it, and launches only a path from the
  owner's list with `os.startfile`, no shell and no arguments. A listed website opens with
  `os.startfile(url)` or `[browser.exe, url]` for the chosen browser; the address is http(s)
  only and re-checked first. A `.lnk` that changed since it was added is refused (ADR-0057).
  A listed document or folder opens with `os.startfile`; only an allowlist of document
  extensions is accepted (never `.exe`, `.bat`, `.ps1`, `.vbs`, `.js`, `.hta`, `.msi`, `.reg`,
  macro-enabled Office files, `.html` or `.svg`), checked on the given and resolved path, and
  network paths and alternate data streams are refused.
  Adding from Macro settings needs a passkey assertion over the exact name, kind and target.
- **Paths (ADR-0014):** a target must already be a canonical absolute path inside a PRIVATE root
  the owner added with `syrion roots add`. Refused without touching the disk: `..` and `.`
  segments, relative paths, UNC and `\\?\` / `\\.\` prefixes, alternate data streams, device
  names, a trailing dot or space, reserved characters, anything inside a RESTRICTED root, and the
  runtime's own data folder. The file is then opened without following links, and the opened
  handle is refused if it is a link, has another hard link, or its final path differs from the
  target (a junction, symlink, short name or mount point on the way). Reading and listing use that
  same handle. The checks run at proposal and again after the approval is consumed.
- **Windows permissions (ADR-0017):** `scripts\windows\Set-SyrionAccess.ps1` creates the
  standard account `syrion-runtime` and limits the data folder (`%ProgramData%\Syrion`) to SYSTEM,
  Administrators, the owner and that account. It gives the account read access to PRIVATE roots
  and an NTFS deny on RESTRICTED roots, so Windows refuses those even if the path policy failed.
  It revokes grants for removed roots, and `-Verify` reports any drift. It is optional
  and not applied on the owner's PC, where Syrion runs as the owner (audit finding F-01). It grants
  no write access to the vault, so note writes would fail under that account.
- **File tools (Phase 2d):** `files.read` (UTF-8 text, at most 1 MiB) and `files.list` (one level,
  at most 500 entries, links shown but never followed). Both are R0 and take no parameters. No HTTP
  route proposes or executes an operation; agents call the gateway in-process.
- **Note tools (Phase 6a, ADR-0029):** `obsidian.read_note` (one `.md` note in the vault, UTF-8, at
  most 1 MiB, no parameters) and `obsidian.search` (one line of 1–200 characters, plain text, at
  most 5,000 notes, 64 MiB in all and 50 results of 3 lines each). Both are R0, read through the
  same checked handles as the file tools, skip hidden folders (`.obsidian`, `.git`, …) and refuse a
  switched-off source with `source_off`. Links and embeds inside a note are never followed. The
  notes agent (`agent_id: notes`) proposes them in-process for the dashboard's Notes page over a
  same-origin, session-checked WebSocket, and sends each result only to the page that asked.
- **Note writes (Phase 6b, ADR-0030):** `obsidian.create_note`, `obsidian.edit_note` and
  `obsidian.move_note` are R1, reversible and `local_only`: the relay refuses to approve them from a
  phone, even with remote high-risk approvals on. The approved params are the exact text, or the
  old and new pieces plus the SHA-256 of the note as read; an edit whose note changed meanwhile is
  refused (`changed`). None of them overwrites a file, writes into a hidden or RESTRICTED folder,
  touches a RESTRICTED note, or writes text that would make a note RESTRICTED (a secret or a
  `classification: restricted` line). An edit first copies the note to `<data dir>
ote-backups`,
  outside the vault, kept 30 days; `syrion notes restore` works at the PC only, checks the backup's
  hash, backs up what it replaces and is audited as `note.restored`.
- **Job Finder (Phase 8a, ADR-0031):** `jobfinder.read` is R0 with no parameters. Its target is
  the clone set at the PC with `syrion jobs set` (a git working tree with an `https://` origin,
  outside Syrion's data folder). It runs git without a shell, prompts, hooks, submodules or
  inherited `GIT_*` variables, with timeouts and only `https` allowed, fetches `main` into
  `refs/remotes/origin/main` only and reads `data/matches.json` from that commit (at most 4 MiB
  and 1,000 matches). It never checks out, merges or pulls, and never reads `profile.json` or
  `seen.json`. Every field is cleaned (control, format and private-use characters and deceptive
  Unicode removed, lengths capped, links `https://` only) and shown as plain text; job text can't
  propose or approve anything (S-10). The jobs agent (`agent_id: jobs`) proposes it for the Jobs
  page over a same-origin, session-checked WebSocket; the page keeps the result in memory only.
  On a paired phone (8a-1b) the same card is asked for with sealed `jobs.*` requests and approved
  with the phone's own passkey. The read runs on a thread of its own, not in the relay's inbox
  loop, so a stop is still handled at once. Its result stays in the runtime's memory only until
  the phone has taken every page, asks again, or 5 minutes pass, and goes only to that phone.
  Syrion never applies to a job.
- **Source switches (ADR-0029):** Settings → Sources and `syrion sources` turn the vault, Job
  Finder, Groq or Gemini off at once. Turning one on from the dashboard needs a fresh PC passkey assertion over a
  challenge naming the source and its state, and is refused during an emergency stop. A switch
  never adds a folder or lifts a restriction.
- **URLs (web tools):** HTTPS only. Hosts are shown on the card. Private, loopback and link-local
  IP ranges are blocked after DNS resolution and again when connecting (SSRF and DNS rebinding
  protection). Redirect hops are revalidated.
- **No general shell.** Command tools have fixed executables and argument schemas, run in a
  low-privilege worker process with a timeout, and never pass input through a shell interpreter.

## 5. Cloud data transmission

Before anything is sent to Groq or Gemini, the card shows: provider, model, the **exact payload**
(prompt, system prompt and included context), files or notes included with their classification,
purpose, and estimated cost. Each transmission is a separate R2 approval.

- No silent fallback. If a provider fails, the router reports the failure. Trying another provider
  is a new request needing a new approval.
- PRIVATE content in a cloud payload is highlighted. RESTRICTED content can never be included.
- Cards (Phase 4b, ADR-0022): a message to a cloud model makes a `cloud.chat` card with every
  message that would be sent, in full. Nothing is sent until the owner approves it with a passkey
  and the gateway consumes it, and the router checks that each request matches a consumed approval
  and is sent once. Content is PRIVATE unless the owner marks it as containing nothing private;
  PRIVATE content is refused for Gemini's free tier, which may train on it. Text that looks like a
  secret is RESTRICTED and refused for every provider. A failure is never retried.
- Attachments (Part 8a-2b, ADR-0032): a request whose new message has an attachment (a Job
  Finder match, today's top matches, a study guide or a vault note), or whose history carries
  one, is always PRIVATE, whatever the owner ticked. So Groq gets it only through its card, marked
  PRIVATE, and Gemini's free tier never gets it (`private_to_trainer`).
- Chat search (Part 6d-1, ADR-0033): a request carrying passages Chat search found, or whose
  history has an answer given from them, is always PRIVATE the same way. The card lists every
  passage, and the dashboard doesn't search at all for a provider whose free tier trains.
- Usage and limits (Phase 4c, ADR-0023): every send is counted in `cloud_usage` before it goes,
  in the same transaction that checks the limits. Each cloud model has a daily request limit, a
  daily token limit where the provider publishes one, and a monthly spending cap. The defaults are a
  tenth below the free tier's published limits, and every cap is $0. Limits are checked before a
  card is made and again at send. Over a limit the request is refused with `daily_limit` or
  `spend_cap`, never sent to another model. The owner changes limits only at the PC with
  `syrion cloud limits`, and each change is audited. The dashboard's Usage page shows them
  read-only.
- Free tier only. Paid usage is off: `cloud_usage.tier` allows only `free`, and a free-tier
  request is charged $0.

**If billing is turned on at a provider.** Syrion can't tell which tier a key is on, because
neither Groq's nor Gemini's API reports it. Until a paid tier is added as its own reviewed change,
Syrion treats every request as free tier:

- Each request is recorded with a $0 charge, so the spending cap does not see real charges.
- The per-model daily limits still hold: 18 a day for Gemini 3.8 Flash, 450 for 3.5 Flash Lite
  and 900 for each Groq model. Every message still needs a passkey approval, so charges are
  bounded by how many messages the owner approves.
- The Usage page's paid-equivalent cost estimates what the provider would bill, from the published
  prices in the model registry, checked on 2026-11-29.
- PRIVATE content stays blocked from Gemini, even though Google's paid terms say requests aren't
  used for training.

Enabling a paid tier needs, in order:

1. a migration that adds `paid` to `cloud_usage.tier`
2. a per-model tier setting that only the owner can change at the PC
3. a spending cap above $0, which refuses any request that would take the month's charges past it
4. an ADR for any change to the PRIVATE rule

At the provider, set a budget as well. A Google Cloud budget only alerts and does not stop charges,
so Syrion's cap is the stop.

## 6. Data classification

| Class | Examples | Agent access | Cloud |
|---|---|---|---|
| PUBLIC | General references, public docs | Approval per operation | Approval per transmission |
| PRIVATE | Personal notes, career, projects, business | Approval per operation | Separate approval, highlighted |
| RESTRICTED | Credentials, secrets, identity documents, confidential material | **Never**: blocked by policy, cannot be approved | **Never** |

Roots classify folders: a folder added with `syrion roots add --restricted` is RESTRICTED, and the
file and note tools refuse it and leave it out of listings. Since Phase 6a (ADR-0029) the vault's
notes are also classified by the rules below. `syrion vault set` adds the vault's `99_Restricted`
as a RESTRICTED root, and any folder named `Restricted` or ending in `_Restricted` is RESTRICTED
too. Frontmatter is read by a small line parser, never a YAML library, and a malformed block counts
as PRIVATE. Frontmatter and secret checks run on the text after the approval is consumed; a
RESTRICTED note returns the refusal `restricted` with none of its content, and search skips it
without a trace (S-14).

Classification comes from folder rules (for example `Restricted/` folders and configured paths),
note frontmatter (`classification: restricted`), and secret-pattern detection (keys and tokens). The
most restrictive applicable class wins.

## 7. Authentication and sessions

- **Passkeys (WebAuthn)** for both dashboards. No passwords by default. If a fallback password is
  ever added, it uses Argon2id.
- **Recovery:** at least two registered authenticators (for example a phone passkey and a hardware
  key or second device). There are no offline recovery codes:
  `uv run syrion passkey enroll` on the PC is the recovery path: it prints a one-time code, valid
  10 minutes, that adds a passkey at `http://localhost:8765/enroll/`. The same command adds the
  first passkey, so nobody without a shell on the PC can enroll one. Register two.
- **Relay sessions:** `__Host-` prefixed cookies (Secure, HttpOnly, SameSite=Strict, Path=/, no
  Domain attribute) so cookies from other `josepaulotimbang.com` subdomains can't overwrite or read
  them. Short idle timeout, CSRF tokens on state-changing requests, and rate-limited login.
- **Runtime ↔ relay:** a 256-bit device token, stored only as a hash on the relay and in Credential
  Manager on the PC. It can be rotated and revoked from the local dashboard. Runtime routes refuse
  any request with an `Origin` header.
- **Relay login (ADR-0024):** the relay never registers a passkey. The runtime verifies
  registrations at home and pushes the public keys (ES256 or RS256 only); it also pushes the paired
  device IDs. Revoking at home removes the passkey from the relay and ends its sessions. Sessions
  are 15 minutes idle and 8 hours absolute, stored as SHA-256. 10 failed logins per address or 50
  in all in 5 minutes return 429.
- **Phone passkeys (ADR-0025):** a paired phone registers its own passkey for the relay's RP ID
  during pairing; the runtime verifies it at home. Local and relay passkeys are kept apart: the
  local dashboard lists and revokes only `localhost` ones, and a phone's passkey is revoked with
  its device.
- **Local dashboard (ADR-0013):** the runtime binds to `127.0.0.1` only and serves the dashboard
  itself at `http://localhost:8765`; page requests to `127.0.0.1` are redirected there because the
  passkey RP ID is `localhost`. Host and Origin headers are validated (DNS rebinding protection).
  State-changing requests need an allowed `Origin` and a JSON body of at most 64 KiB.
- **Local sessions:** passkey login with user verification required. A 256-bit token in an
  HttpOnly, SameSite=Strict cookie on `Path=/api`, stored only as a SHA-256 hash; 15 minutes idle,
  8 hours absolute. No `Secure` flag or `__Host-` prefix, because the origin is loopback HTTP.
  Revoking a passkey ends its sessions; the dashboard refuses to revoke the last one (the CLI
  `syrion passkey revoke` can). 10 failed logins or enrollments in 5 minutes return 429.

## 8. End-to-end encryption over the relay

([ADR-0005](decisions/0005-end-to-end-relay-encryption.md), amended by
[ADR-0025](decisions/0025-relay-pairing-and-envelope-keys.md))

- **Pairing** starts on the local dashboard, which shows a QR code holding a one-time 128-bit
  secret in the URL fragment. The phone generates an X25519 key pair (WebCrypto, non-extractable)
  and a passkey for the relay's RP ID, and sends both through the relay, MACed with a key derived
  from the secret; the runtime answers with its own key the same way. Both sides derive a 6-digit
  code from both public keys. The owner types the phone's code on the PC (one attempt) and confirms
  with a local passkey. Pairings last 10 minutes.
- Each envelope is encrypted with AES-256-GCM under one of two keys (`in`, `out`) derived with
  HKDF-SHA256 from the X25519 secret, salted with the pairing secret. The associated data covers
  version, kind, device, sequence and timestamp. Each direction, and status, keeps its own last
  sequence; an envelope needs a higher one and a timestamp within 5 minutes. A forgery moves
  nothing. Device keys are kept in Credential Manager.
- A paired device may ask only for chat, the approvals list, approve, deny, stop, resume,
  status and Job Finder's matches (ADR-0031). Approve and resume need a fresh assertion from the device's own passkey each time.
  Actions are audited with actor `relay:<device>`.
- The relay stores ciphertext and minimal routing metadata only: direction, device, sequence,
  timestamp and size. The message type is inside the ciphertext. Envelopes live 15 minutes at most. Sequence numbers and timestamps
  prevent replay and reordering. Devices can be revoked one at a time.
- **In the phone's browser (ADR-0026):** the X25519 private key is never stored; it lives in the
  pair page's memory until pairing ends. IndexedDB keeps only the two derived AES-GCM keys as
  non-extractable `CryptoKey`s, the device id, its label and the sequence counters. The pairing
  secret is read from the URL fragment once and removed from the address bar and history. The
  relay's CSRF token stays in memory; nothing goes in `localStorage`. A request the PC doesn't
  answer in 60 seconds is reported as such, never retried elsewhere.
- **The served site is checked (ADR-0027, T-03).** Every 15 minutes the runtime compares every
  file the relay's site serves, and each page's CSP, with the manifest on the latest GitHub
  release. Until a check passes, and once the last pass is 35 minutes old, the PC refuses remote
  approve and resume with `site_unverified`. Deny, stop, chat and status still work.
- **High-risk approvals stay on the PC by default.** A phone gets `local_only` for any R2 item
  until the owner runs `syrion relay r2 allow` at the PC (`syrion relay r2 deny` turns it off
  again). The phone shows "Approve this on your PC" and can still deny.

## 9. Emergency stop

- Triggers: a button on both dashboards (the remote trigger travels as a signed envelope), a
  system-tray action, and a global hotkey on the PC.
- Effect: sets a persisted stop flag that the gateway checks before **every** operation; cancels
  pending approvals and cancellable tasks (including in-flight Ollama and cloud requests); lists
  operations that could not be cancelled; and records the stop in the audit log.
- **Resume** requires a deliberate passkey-signed action. Restarting the runtime does not clear the
  flag.
- **Closing is not stopping (ADR-0060):** `syrion runtime quit` closes the runtime cleanly, and a
  start at sign-in brings it back with any stop still on. It needs no passkey because a closed
  runtime does nothing; the stop, not closing, is how to halt Syrion while it stays reachable.
- **Built (Phase 2d-2a, ADR-0015):** the stop is a row in `emergency_stops`. The gateway checks it
  inside the transaction of propose, approve and consume, and again before running a consumed
  operation, so nothing slips past a stop. A refused step gets the code `stopped`. Triggers today:
  `uv run syrion stop [--reason TEXT]` at the PC (no login) and the Stop button in the local
  dashboard (session). Phase 2d-2b adds `syrion tray` (ADR-0016): a tray menu and the global
  hotkey Ctrl+Alt+Shift+S, which write the stop straight into the database. If another program
  owns the hotkey, the tray says so and never picks another key. A paired phone
  can stop Syrion too (Phase 5, `stop.engage` in a sealed message).
  Engaging cancels pending and approved requests in the same transaction. Running operations are
  listed but not interrupted. Resume signs a `syrion.resume` challenge naming the stop's id, so
  an approval signature, or a signature for an earlier stop, can't end it. There is no command-line
  resume. `uv run syrion status` shows whether a stop is on.
- **Model requests (Phase 3a, ADR-0018):** the LLM router refuses a new request while a stop is on.
  During a reply it checks the stop about every 0.5 s and closes the connection to Ollama, which
  stops generation, so the reply ends with `stopped`. A model that is still loading and has sent
  nothing yet notices the stop when it sends its first line.
- **Resource guard (Phase 3b, ADR-0019):** before Ollama loads a model, the router checks free VRAM
  and RAM. If they are too low, or can't be read, the request is refused with
  `insufficient_resources` and nothing is sent. Syrion never switches to another model on its own
  (ADR-0009); the refusal names the models that fit, and the owner chooses. Choosing Auto in Chat
  (ADR-0063) lets the runtime pick a local model that fits before anything is sent; never a cloud
  model, and never a second try after a failure.
- **Dashboard chat (Phase 3c, ADR-0020):** an emergency stop from any source ends a chat reply
  within about 0.5 s, even while the model is still loading. So do the Stop reply button and
  closing the chat. What had arrived is kept, marked `stopped`.

## 10. Audit log

- Append-only SQLite table `audit_events` with a hash chain (ADR-0012): each event's SHA-256 covers
  its own fields and the previous event's hash, starting from 64 zeros. Triggers refuse `UPDATE` and
  `DELETE`; a unique `prev_hash` makes a fork impossible to insert.
- **Same transaction.** Every gateway state change writes its event in the transaction that makes
  the change, so a change is never committed without its event, and an event is never committed
  without its change. If the event cannot be written, the change rolls back. Every transaction
  starts with `BEGIN IMMEDIATE`, so appends are serialized and concurrent writers build one chain.
- **Gateway events (Phase 2b):** `operation.proposed`, `operation.refused` (a proposal the
  gateway rejected), `approval.approved`, `approval.denied`, `approval.cancelled`,
  `approval.expired`, `approval.consumed`, `approval.refused` (a refused approve, deny, cancel or
  consume, with the step and reason code), `approval.integrity_error`, `operation.executed` (with a
  hash and the size of the result) and `operation.failed` (with a reason code).
- **Roots (Phase 2d):** `root.added` and `root.removed`, with the root id and classification.
- **Emergency stop (Phase 2d):** `stop.engaged` (source, number cancelled, number in flight),
  `stop.repeated`, `stop.resumed` and `stop.resume_refused` (with a code), plus one
  `approval.cancelled` with reason `emergency_stop` for each cancelled request. The stop reason is
  not logged.
- **Authentication events (Phase 2c):** `auth.enrollment_created`, `auth.enrollment_refused`,
  `auth.passkey_registered`, `auth.passkey_revoked` (with the number of sessions ended),
  `auth.login`, `auth.login_failed` (with a reason code), `auth.logout` and `auth.session_ended`
  (idle, expired or revoked). Failures are logged with actor `unknown-client`; codes, tokens,
  challenges and public keys are never logged.
- **Model usage (Phase 3a, ADR-0018)** is not an audit event. Each request through the LLM router
  adds a row to `llm_usage` with the provider, model, outcome, error code, token counts and timings.
  The table has no column for prompts or replies. A request the resource guard refuses is sent
  nowhere and adds no row.
- **Chat history (Phase 3c, ADR-0020):** `chat.conversation_deleted` (conversation id and message
  count) and `chat.history_deleted` (counts), written in the deleting transaction. Message text is
  never logged. Deletes overwrite the text in the database file (`secure_delete`) and checkpoint
  the write-ahead log.
- **API keys (Phase 4a, ADR-0021):** `cloud.key_set` (provider, and whether a key was replaced)
  and `cloud.key_removed` (provider). The key is never logged.
- **Cloud transmissions (Phase 4b, ADR-0022):** `cloud.transmitted` (provider, model,
  classification, outcome, error code, token counts), with the approval id and operation hash.
  The text is never logged.
- **Cloud limits (Phase 4c, ADR-0023):** `cloud.limits_changed` (provider, model, the old and new
  limits, and whether the new ones are the defaults), written by `syrion cloud limits` at the PC.
  Each send's counts and cost are in the `cloud_usage` table, never the text.
- **Relay (Phase 5b, ADR-0025):** `relay.token_set` (whether a token was replaced),
  `relay.enabled` (the address), `relay.disabled`, `relay.device_paired` (device, passkey,
  label), `relay.pair_refused` (a reason code) and `relay.device_revoked`. Secrets, codes and
  keys are never logged.
- **Relay site and remote policy (Phase 5d, ADR-0027):** `relay.site_checked` (state, release
  commit, a detail code or count, and up to 20 differing paths; one per change of state, not per
  check), `relay.refused` (actor `relay:<device>`: `site_unverified` or `local_only`, with the
  approval ids) and `relay.remote_high_risk` (whether phones may approve R2, written at the PC
  only on a change).
- **Features added since** name their own events in their decision records.
- Events hold identifiers, hashes, tool names, risk tiers and reason codes only: never operation
  parameters, targets, file content, secrets or passkey material. Malformed identifiers from a
  caller are replaced (`invalid-agent-id`, or left empty) rather than written to the log. Event
  data is canonical JSON of at most 4 KiB.
- `uv run syrion audit verify [--database PATH]` opens the database read-only and recomputes every
  link. It reports the first broken event (edited, removed, reordered or forged), prints the newest
  event number and head hash, and exits 0 when intact, 1 when broken and 2 when there is no
  database or no audit log.
- **Known limit.** Someone who can write the database file can drop the triggers and delete the
  newest events; the shorter chain still verifies. Only a copy of the head hash kept off the PC
  detects that, so `audit verify` prints it for the owner to note. Copying the head
  hash off the PC automatically is not built (THREAT_MODEL open question 3). The runtime's Windows
  account and file ACLs (ADR-0017) would be the main defence, but are not applied on the owner's PC
  (audit finding F-01).

## 11. Secrets

- API keys (`GROQ_API_KEY`, `GEMINI_API_KEY`) live in Windows Credential Manager under the runtime
  account. A `.env` file is allowed only during development, is git-ignored, and sits outside
  tool-readable roots.
- Never in frontend code, browser storage, logs, the relay database, or installers.
- `.env.example` contains names and comments only.
- **Built (Phase 4a, ADR-0021):** `syrion keys set|list|remove groq|gemini` stores each key as a
  Credential Manager generic credential (`Syrion/groq`, `Syrion/gemini`) for the Windows account
  that runs it, read with a hidden prompt. In memory a key never shows in `repr`, logs or
  pickles. The runtime reads no API key from environment variables or `.env`.
- **Built (Phase 8b-4, ADR-0045):** `syrion keys set|remove github` stores the owner's
  fine-grained GitHub token (`Syrion/github`) the same way: the job-finder repository only, only
  "Actions: Read and write", with an expiry. It is read only into the `Authorization` header of
  requests to api.github.com.
- **Built (Phase 5b, ADR-0025):** the relay device token (`Syrion/relay-token`, set by
  `syrion relay setup`, which prints only its SHA-256) and each paired device's envelope keys
  (`Syrion/relay-device-<id>`) live in Credential Manager, never in the database.
- **Built (ADR-0064):** the Mail agent's Google sign-in (`Syrion/mail-google`: the owner's
  Desktop OAuth client id and secret and the refresh token) is stored by `syrion mail connect` at
  the PC, never in the database, a log, a backup or a config export; access tokens stay in
  memory. `syrion mail disconnect` revokes it at Google and removes it.
- CI runs secret scanning on every push. A test asserts that no key pattern appears in the
  dashboard build output.

### 11a. Backups (Phase 10a, ADR-0052)

- A backup is a checked snapshot of `syrion.db` with `sessions` and `auth_challenges` emptied. No
  secret is in it: every key and token above is in Credential Manager, and passkeys are public
  keys.
- **Backups are not encrypted, by the owner's choice.** Their protection is the folder: chosen
  only at the PC (`syrion backup set`), never a drive root, never inside or holding the data
  folder or an allowed folder, added to the folders roots may never cover, and its permissions
  replaced with the owner, SYSTEM and Administrators only. A lost backup drive exposes chats,
  the audit log and the search index.
- The dashboard only shows status. Restore is a command at the PC, refused while the runtime
  answers on its address, after the backup's manifest, SHA-256, schema revision, row counts and
  SQLite integrity check all pass; the replaced database is kept, and the restore is audited.

## 12. Web security (relay and dashboards)

Strict CSP (no inline script, `connect-src` limited to the relay or localhost), HSTS, `X-Content-
Type-Options`, `Referrer-Policy: no-referrer`, a `Permissions-Policy` that blocks all features except
the microphone (Phase 9), `frame-ancestors 'none'`, and a strict CORS allowlist. All SQL uses
prepared statements. Output is encoded by context. Uploads (voice, Phase 9) have size, type and
duration limits and are never executed or served back.

Voice (ADR-0051): the runtime sends `Permissions-Policy: microphone=(self)`, so only the
dashboard's own origin may ask for the microphone, and only on the owner's press (Talk, or
Hands-free, which keeps it open until turned off and sends only speech that starts with the wake
word; tools and cloud requests still need their approval cards). Recordings are
16 kHz mono 16-bit WAV of 0.3–60 s, `audio/wav` only, with the size checked from the header and
again while the body streams; they are read in memory by the standard library and never written,
decoded by FFmpeg, logged or stored. The voice routes need the session and the runtime's Origin,
are refused under the emergency stop and run one request at a time. The relay doesn't forward them;
a paired phone has its own sealed requests instead (below). Voice models come only from `syrion voice setup`, pinned by commit and SHA-256, and are
checked again on load.

Wake by voice (ADR-0058): off by default. Turning it on needs a passkey (or `syrion voice wake on`
at the PC); turning it off doesn't; both are audited. While on, the runtime itself keeps Windows'
default microphone open, checks at most the first 3 s of each stretch of speech in memory for the
name and keeps nothing. A wake only opens the local Chat page (`http://localhost:<port>/chat/`) or
wakes an open one: no message is sent, and whatever follows goes through Hands-free and its cards.
It is quiet while Chat's Hands-free listens, during an emergency stop, while the voice model is
busy and for 8 s after a wake. The routes need the session, turning on needs the runtime's Origin,
and none is relayed.

Voice on a paired phone (ADR-0059): the sealed requests `voice.status`, `voice.hear`,
`voice.speak` and `voice.part` use the same `VoiceService`, so the emergency stop, one request at a
time and the length limits apply. A phone's recording arrives as G.711 mu-law in base64url parts of
at most 22 KiB, at most 60 s in all; the PC turns it into samples with a 256-entry table, so no
audio decoder runs on what a device sends. Spoken replies are encoded on the PC from Piper's own
audio (PyAV: Opus or AAC). Unfinished recordings and unsent reply parts are kept in memory, one of
each per phone, for at most 60 s. Nothing is written to disk or logged but lengths and timing. The
relay sees only the number and size of messages.

The local dashboard's pages are a static Next.js export that inlines a few bootstrap scripts. The
runtime allows exactly those by SHA-256 hash, computed per HTML file, and nothing else inline:
`script-src 'self' 'sha256-…'`, `style-src 'self'`, `connect-src 'self'`, `default-src 'none'`,
and `'none'` for `base-uri`, `form-action` and `frame-ancestors`. The page CSP is also sent on 304
revalidations, because browsers apply those headers to the cached page. API responses get
`default-src 'none'` and `Cache-Control: no-store`.

The relay's API sends the same `default-src 'none'` CSP with `frame-ancestors`, `base-uri` and
`form-action` set to `'none'`, `no-store`, `nosniff`, `X-Frame-Options: DENY`,
`Cross-Origin-Resource-Policy: same-origin`, `Referrer-Policy: no-referrer`, and HSTS (two years)
over HTTPS. It has no CORS: only the configured origin is accepted, `Sec-Fetch-Site` must be
`same-origin` when sent, and state-changing requests need an HMAC CSRF header. Errors never echo
input, and a crash logs only the exception's class and location.

On Hostinger the static site's headers come from the `.htaccess` the deploy writes (ADR-0027):
HTTPS only (redirected to the configured origin, never the request's `Host`), HSTS, the same
headers as above, no directory listing, and dotfiles and PHP refused outside `api/`. Apache can't
vary a header per file, so one CSP covers every page: the union of every page's inline-script
hashes. `api/.htaccess` routes everything to `index.php`, refuses plain HTTP and sends
`default-src 'none'`.

## 13. Prompt injection and RAG safety

- Retrieved notes, web pages, tool output and transcripts are wrapped and labelled as **data** in
  prompts. They can influence what an agent proposes, but never what it is allowed to do.
- Every resulting operation still needs a human-approved card showing its provenance.
- Chat attachments (ADR-0032) are cleaned like Job Finder's fields, fenced between
  `<<<ATTACHMENT` and `ATTACHMENT>>>` with every run of three or more `<` or `>` inside broken up,
  and introduced as data, not instructions, before the owner's message. The chat has no tools, so
  an attachment can at worst mislead an answer.
- Retrieval filters by classification and folder permissions **before** content reaches a model.
- Indexing records each source's hash, so changed or poisoned notes can be detected and re-reviewed.
- Chat search (ADR-0033) re-checks every vault passage when it is retrieved, through the same
  checks as reading a note: still in the vault, not hidden, not RESTRICTED by folder, frontmatter
  or content, and its SHA-256 the one indexed. A changed note is re-indexed and left out of that
  answer; one that fails a check leaves the index (S-14, T-17). Passages are fenced between
  `<<<SOURCE n: …` and `SOURCE n>>>` like attachments, every answer lists its sources, and the
  `chat.searched` audit event records the paths and hashes used, never the question or the text.
  The index lives in `syrion.db`, is capped at 20,000 passages and 200 MB, and is deleted under
  `secure_delete` when its switch goes off.
- Job Finder in Chat search (6d-2) is read from the clone's last fetched commit with the same
  reader and field cleaning as the Jobs page, never fetched by the indexer, never `profile.json`
  or `seen.json`, and used only while the `jobs` source is on. It is PRIVATE like every passage.
- Code projects in Chat search (ADR-0054) are only the repositories project notes name, resolved
  inside the projects folder as the note refresh resolves them, and read through offline git from
  `HEAD`: never the working folder (so `.env` and uncommitted files are out of reach), never
  source code, never fetched. Files over 256 KiB, and any file or commit subject that matches a
  secret pattern, are left out. They are used only while the `code` and vault sources are on and
  the projects folder is set, and are PRIVATE like every passage.
- Imported ChatGPT and Claude chats (ADR-0034) are untrusted data. The importer reads only
  `conversations.json` from the export, capped at 512 MiB however the ZIP describes it, never
  images or attachments. Each message is written inside a fenced `~~~text` block longer than any
  tilde run in it, so Obsidian renders nothing (no remote images, embeds or links). A conversation
  the secret scan flags is not written at all, existing notes are never overwritten, and
  `chats.imported` records counts only. The `chatgpt` and `claude` sources start off; while off,
  their archive folders are hidden from the note tools, the index and retrieval. Claude's projects
  and memories ZIPs (ADR-0034 amendment) are read the same way into `...\Claude\Projects` and
  `...\Claude\Memories`, under the same switch; headings taken from any export have `[ ] < >`
  replaced, so no link, image or tag forms outside the fenced text.
- Refreshing a project note (ADR-0035) reads only committed files at `HEAD` through git (README,
  roadmap, the last 20 commit subjects), never the working folder, with every git transport,
  hook and filter off. The `repo:` value must name a real folder inside the projects folder the
  owner set at the PC, without links, and the top of a repository. Secret-flagged files and
  subjects are left out. The read and the resulting edit are two cards; the edit is approved on the
  PC only. Only the local `gemma3:4b` drafts, fenced between `<<<DATA` and `DATA>>>`, and its
  answer can only become capped bullet lines in the Stack, Now and Next sections.
- Sorting the phone inbox (ADR-0038) reads only `00_Inbox/Mobile` with `obsidian.read_inbox`
  (R0, `local_only`, at most 15 notes and 1,000 characters each, RESTRICTED notes skipped). Only
  the local `gemma3:4b` reads them, fenced as data, and its answer is held to a schema of the
  listed folders, which never include `00_Inbox`, `99_Restricted`, restricted, hidden, template,
  attachment or AI chat folders; word rules suggest when it can't. The page is sent the notes'
  names, not their text. Every move is its own `obsidian.move_note` card approved on the PC.
- The website check (ADR-0039) runs from the PC only and only reads: one `GET /` of an
  `https://` home page by name, with no cookies or credentials, reading only the status line and
  the certificate's expiry, never following redirects. Every address a name resolves to must be
  public, and the connected peer is checked again, so a site can't be pointed at the home
  network or a metadata address. Adding a site needs a PC passkey over a challenge naming it;
  the relay never forwards the Websites routes, so a phone can't change the list. The timer
  skips its checks during an emergency stop.
- The Mail agent (ADR-0064) reads one decoy Gmail account with `gmail.readonly` only, so Google
  refuses any send, delete or change; a sign-in granting more is revoked. Email is untrusted: it
  is kept as plain text (no HTML shown, no remote image, no attachment downloaded, no link
  followed), links are shown as text with their real host, and rules mark Suspicious mail
  (sender checks from the first ARC record, lookalike domains, lying links, dangerous
  attachments, pressure). The local model only sorts and summarises, fenced and with no tools,
  can only raise a verdict and never sees Suspicious mail; mail never goes to a cloud model.
  Suspicious mail is never indexed for Chat search, mail is never searched from the phone, the
  phone's brief gets counts only, the relay forwards no `/api/mail` route, and backups hold no
  mail.
- The Receipts agent (ADR-0065) treats every uploaded picture as untrusted: only JPEG, PNG and
  WebP are opened, a picture over 40 megapixels is refused before decoding, and every picture is
  re-encoded as a plain JPEG at most 1600 px a side, so no EXIF (location, time, camera) is kept.
  Only a local vision model (`gemma3:4b`) reads it, fenced as data, with no tools, its JSON answer
  parsed strictly; the registry refuses pictures for cloud models. Rules flag what doesn't add up
  and nothing counts until the owner confirms. A phone uploads through the relay's envelope in
  parts and can correct and confirm, but never gets the picture back and cannot delete. The audit
  log holds ids only. Receipts are kept in backups, which are protected as in section 11a.
- The Expenses agent (ADR-0066) only reads confirmed receipts and works out totals with plain
  arithmetic: no model, no tools. Its settings are saved on the PC only (same origin, unknown
  fields refused) and audited with the period and schedule only, never a payday or a budget. The
  CSV download is PC only and formula-safe: a cell starting with `=`, `+`, `-`, `@`, a tab or a
  carriage return gets a leading `'`. A paired phone gets the report through the relay's envelope
  and cannot change settings.
- The Calendar agent (ADR-0067) signs in to the decoy account only, with `calendar.app.created`
  and `calendar.freebusy` (a wider grant is ended and refused), so Google lets it change only the
  one "Syrion" calendar it made and see only busy times elsewhere; its refresh token is kept apart
  from Mail's. A typed line is read by a local model only, fenced, with no tools, and its answer is
  checked strictly. Each add or remove is an R1 card naming exactly one event by Syrion's own id
  and the Syrion calendar's id; anything else in the operation is refused, at proposal and again
  before it runs. Clashes are put on the card. The phone can propose but not change which
  calendars are checked. The audit log holds ids only.
- The weekly project review (ADR-0040) is one R0 `projects.review` card approved on the PC. It
  reads only commit subjects from the last 7 days through offline git (no hooks, shell or
  network), never the working folder or a file, and leaves out subjects that look like a key.
  Only the local `gemma3:4b` reads them, fenced as data and held to a schema; a cloud model is
  never used. Saving is an ordinary `obsidian.create_note` card that never overwrites. The brief
  shows only each project's name and commit count. Its card is `local_only`, so a phone can't
  approve it.
- The application tracker (ADR-0041) is the Career agent, allowed only `career.read_applications`,
  `obsidian.create_note` and `obsidian.edit_note`, and it never uses a model. Its socket works on
  the PC only and every card is approved there. The page names a Job Finder match or a loaded
  note; the agent builds the path, the note text and the two-line status edit itself, in
  `02_Areas/Career/Applications` only, a folder it never creates. Creates never overwrite, a
  logged job is refused, and an edit keeps a backup and is refused if the note changed. The brief
  shows only counts by status. Syrion never applies for a job or sends anything.
- The study plan (ADR-0042) adds one tool to the Career agent, `career.read_gaps`: R0,
  `local_only`, no fetch. It reads only the score, gap lines and tech stack of the week's best 30
  eligible matches (never a company, title, letter or link, never `profile.json` or `seen.json`)
  and leaves out lines that look like a key. Only the local model reads them, fenced as data;
  Syrion counts how many matches asked for each topic itself and falls back to counted tech names,
  never to another model. Saving is an ordinary create card that never overwrites, in a folder
  Syrion never makes. The brief shows only topic names.
- Interview prep (ADR-0043) adds `career.read_prep` to the Career agent: R0, `local_only`, no
  fetch, and no model. The page sends only a loaded application's path; the agent takes the job
  id from its own load and reads that one match (never `profile.json` or `seen.json`). Project
  notes are read as Chat search reads them, and only their title, status, Next item and the tech
  names they mention are kept. The saved note breaks up wiki links and embeds, never overwrites
  and goes in a folder Syrion never makes. Nothing reaches the brief or the phone.
- Interview prep for one logged by hand (ADR-0044) adds `career.read_stack_prep`: R0,
  `local_only`, no fetch, no model. Its only params are the stack the owner typed: 1 to 30 techs
  of at most 60 characters, refused if one looks like a key or password. It reads the project
  notes as above and, only when Job Finder is set and on, the study guides through a read that
  never opens a match, `profile.json` or `seen.json`.
- Starting a fresh Job Finder run (ADR-0045) adds `jobfinder.run`: R2, irreversible,
  `local_only`, no params. The repository comes from the clone's `https://github.com/OWNER/REPO`
  origin; `daily.yml` and `main` are fixed and no inputs are passed. It contacts only
  api.github.com (no environment proxy, no redirects), refuses while a run is queued or running
  and after 3 starts in 24 hours, and shows only short codes, never GitHub's text or the token.
- The Developer agent's repo status (ADR-0046) is allowed only `developer.repo_status`: R0,
  `local_only`, no params, so the page can't name a folder, a repository or a git command. It
  checks only the repositories named by `repo:` lines in open `03_Projects` notes, resolved inside
  the projects folder like the project note refresh, through offline git with no locks, hooks,
  fsmonitor, network protocols or console window; it never fetches and never writes the index.
  Only the branch and counts are kept, in memory until midnight; file names, contents and stash
  messages never leave git, and a branch name that looks like a key is hidden. The relay never
  forwards the Developer routes, and the brief shows only names and counts under its own switch.
- The Productivity agent's Tasks page (ADR-0047) is allowed only `productivity.read_tasks` (R0,
  `local_only`, no params) and `obsidian.edit_note` (R1, `local_only`). The read covers only the
  notes directly in `03_Projects`, skipping finished and RESTRICTED ones, and no model sees it. To
  mark an item done the page sends a note path from the last load and an item number, never text;
  the agent builds the edits from the note as read and checks them in memory, and the edit tool
  backs the note up and applies them only if its hash is unchanged. The relay has no message for
  either, so only this PC can read or change tasks.
- The Research agent (ADR-0048) is allowed only `cloud.chat` (R2) and `obsidian.create_note`
  (R1). Asking reads only what the owner's Chat search switches allow for this PC, re-checked as
  read and audited without the question, and only the local model reads the passages, fenced as
  data. The cloud card carries the question alone, as a new conversation, PRIVATE unless the owner
  ticks otherwise, so a model that trains on free-tier requests, secrets, limits and caps are
  refused as in Chat. Saving takes no text from the page; the agent writes the note, with source
  headings but never passages, into an existing `04_Resources/Research`. The relay has no message
  for it.
- The Business Intelligence agent (ADR-0049) is allowed only `obsidian.create_note` (R1). Its
  counts read Syrion's own database and what other agents already hold in memory, with no model,
  no card and no new store. Saving takes no text or path from the page; the agent writes counts,
  site addresses and model and project names, never application details or note text, as a new
  note in an existing `04_Reviews`, refused before any card if this week's note exists. The relay
  has no message for it.
- The Learning agent (ADR-0050) is allowed only `learning.read_study` (R0, PC only),
  `obsidian.edit_note` (R1) and `obsidian.read_note` (R0). Ticking takes a loaded note and a
  step's place from the page, never a path or text: the agent builds a one-line `[ ]` to `[x]` edit
  from the note as read, refused if the note changed, with a backup first. A quiz reads one note
  the owner names; only the local model reads it, fenced as data, and the page gets the questions,
  never the note's text. Nothing is written by a quiz. The relay has no message for it.

## 14. Supply chain and development

- Pinned dependencies with lockfiles (`uv.lock`, `package-lock.json`, `composer.lock`). Each new
  dependency gets a stated justification in its PR.
- CI: dependency audit (`pip-audit`, `npm audit`, `composer audit`), SAST, secret scanning, SBOM
  generation (CycloneDX), and least-privilege `GITHUB_TOKEN` permissions. Deploy secrets are
  available only to jobs on `main`.
- Branch protection on `main`. Self-review is used as a solo developer and is documented as **not**
  independent review.

## 15. Required security tests

These must pass before the related phase is called complete:

| # | Test |
|---|---|
| S-01 | An agent cannot read a file without approval. |
| S-02 | A read approval cannot be used to modify the file. |
| S-03 | An agent cannot access a path outside allowlisted roots, including via `..`, symlinks, junctions and ADS. |
| S-04 | An agent cannot switch cloud provider or model without a new approval. |
| S-05 | Changing any approved parameter invalidates the approval. |
| S-06 | An expired approval cannot be consumed. |
| S-07 | A consumed approval cannot be replayed, including under concurrent attempts. |
| S-08 | A subagent cannot use its parent's approval or bypass the gateway. |
| S-09 | Emergency stop blocks new operations and survives a restart. |
| S-10 | Text in a document or tool output cannot create, approve or widen an operation. |
| S-11 | API keys never appear in dashboard bundles, logs or relay storage. |
| S-12 | A relay-forged or modified envelope is rejected (bad MAC, wrong sequence, unknown device). |
| S-13 | An approval signed for one agent is rejected for another agent. |
| S-14 | RESTRICTED content cannot be read or transmitted, even with a signed approval. |
| S-15 | The local API rejects foreign Host and Origin headers (DNS rebinding). |
| S-16 | Web tools reject private, loopback and link-local destinations, including after redirects and DNS changes. |

Where each test is proved (paths under `services/runtime/tests/`):

| # | Evidence |
|---|---|
| S-01 | `tools/test_file_tools.py` (`test_s01_*`), `tools/test_paths.py` |
| S-02 | `tools/test_file_tools.py` (`test_s02_*`), `tools/test_paths.py` |
| S-03 | `tools/test_file_tools.py` (`test_s03_*`: `..`, roots, hard links, junctions, swaps after approval), `tools/test_fs.py`, `tools/test_paths.py` (ADS, UNC and device paths) |
| S-04 | `gateway/test_cloud.py` (`test_s04_*`: an approved card can't go to another model or provider, a provider failure never calls another provider, a limit refusal before or after approval sends nothing anywhere), the router's gate tests in the same file, `chat/test_cloud_chat.py` |
| S-05, S-06, S-07 | `gateway/test_security.py`, and again with real tools in `tools/test_file_tools.py` |
| S-08 | A subagent cannot use its parent's approval: `gateway/test_security.py`, `tools/test_file_tools.py`. No tool runs outside the gateway: `gateway/test_boundary.py`. The chat, the first agent, sends to the cloud only through a consumed approval: `gateway/test_cloud.py`, `chat/test_cloud_chat.py`. For every Phase 7 agent (brief, chat, notes, jobs, career, developer, productivity, research, insights, learning), each proposing only from its own allowlist, a subagent or unknown agent proposing nothing, and an approval refused for another agent: `agents/test_registry.py` (parametrized over the registry) |
| S-09 | `gateway/test_stop.py` (`test_s09_*`, including a restart), `auth/test_stop_api.py` |
| S-10 | File text that looks like an operation or approval creates and approves nothing (`tools/test_file_tools.py`, `test_s10_*`), and so do notes (`tools/test_note_tools.py`, `tools/test_note_writes.py`) and job postings (`tools/test_job_finder.py`); passages Chat search finds are fenced as data (`search/test_retrieve.py`) |
| S-11 | Logs: `test_redaction.py`. Dashboard bundle: the CI step "No API keys in the bundle (S-11)". Repository: Gitleaks. Relay storage: by design only (the runtime never sends a key to the relay, which holds sealed envelopes, public keys and hashes); no test of its own |
| S-12 | The relay side (5a): unknown devices, reused sequence numbers, malformed envelopes and clock skew are refused (`services/relay/tests/QueueTest.php`, `ContractTest.php`). The runtime side (5b), with a simulated phone: forged, altered, replayed, reordered, moved, stale and unknown-device envelopes and forged pairing requests are refused (`tests/relay/test_client.py`, `test_pairing.py`, `tests/test_relay_crypto.py`). The browser side (5c): the dashboard reproduces every value in the shared vectors (`e2e/relay-crypto.unit.spec.ts`), and pairing, sign-in, chat, approvals, stop, a revoked phone, an offline PC and voice (ADR-0059) are tested at phone size against a fake relay (`e2e/remote.spec.ts`); the phone's voice requests and their limits (`tests/relay/test_voice.py`) |
| S-13 | `gateway/test_security.py`, `tools/test_file_tools.py` (`test_s08_s13_*`); for every Phase 7 agent, `agents/test_registry.py::test_s08_s13_an_approval_is_only_its_own_agents` |
| S-14 | `tools/test_file_tools.py` (`test_s14_*`), `tools/test_paths.py`; secrets in a cloud payload: `gateway/test_cloud.py` |
| S-15 | `test_local_only.py` |
| S-16 | `websites/test_probe.py` (only public addresses, a name pointing at the PC or home network refused before connecting, the address connected to checked again, no redirects followed); the relay site check: `relay/test_integrity.py` (no redirects, a redirect is a mismatch) |

## 16. Standards referenced

OWASP ASVS, OWASP Top 10 for LLM Applications, the OWASP Cheat Sheet Series (Session Management,
CSRF, SSRF, Password Storage), NIST SSDF (SP 800-218), and W3C WebAuthn Level 2/3. Current versions
are checked when each control is implemented.
