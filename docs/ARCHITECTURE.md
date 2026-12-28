# Syrion Architecture

**Status:** as built through Phase 10 · **Last updated:** 2026-12-19 · **Owner:** Jose Paulo Timbang

Syrion is a personal digital intelligence assistant. Its principle is **local-first,
cloud-assisted, human-controlled**: intelligence runs on the owner's PC, cloud models are used only
with explicit per-request consent, and no agent can authorize its own actions.

Related: [SECURITY.md](SECURITY.md) · [THREAT_MODEL.md](THREAT_MODEL.md) ·
[ROADMAP.md](ROADMAP.md) · [DEPLOYMENT.md](DEPLOYMENT.md) · [COMMANDS.md](COMMANDS.md) ·
[decisions/](decisions/)

---

## 1. Discovery findings (2026-11-28)

These facts were measured on the development machine, not taken from the brief. They describe that
day; later sections describe Syrion as built.

| Area | Finding | Consequence |
|---|---|---|
| CPU | AMD Ryzen 7 3700X, 8 cores / 16 threads | The brief said 3800; equivalent class. CPU offload is viable but slow. |
| RAM | 48 GB | Room for CPU-offloaded model layers and a local vector index. |
| GPU | RTX 2070 Super, 8 GB VRAM, driver 610.88 | **~5.1 GB already used at idle** by desktop apps (browsers, Discord, Overwolf, BlueStacks, Docker, Riot). Realistic free VRAM ≈ 3 GB. |
| Disk | C: 468 GB free, H: 158 GB free | Ample for models, index, backups. |
| Privileges | User is in Administrators, sessions are not elevated | A separate standard account was planned; it is optional (see §6). |
| Ollama | 0.40.16, bound to `127.0.0.1:11434`; only `llama3.1:8b` (Q4_K_M) installed | Safe default binding. Candidate models must be pulled and benchmarked. |
| Toolchain | Node 24.13, npm 11.8, Python 3.14.3, uv 0.13.9, Git 2.53, Docker 29.6, WSL 2.7 | No `gh`, PHP or Composer locally — PHP is developed in a container; CI status is checked in the GitHub UI. |
| Obsidian | Installed | Vault path to be configured by the owner. |
| Job Finder | `JPTWeb01/job-finder`: Python (`requests`, `python-dotenv`), daily GitHub Actions cron, writes `data/matches.json` and `reports/*.md`, pushes to the portfolio API. No HTTP API. | Integrate by adapter, not rewrite (§9). Shares the owner's Groq free quota. |
| Hosting | Hostinger Premium shared: PHP 8.x per site, MySQL, SSH (port 65002), cron, LiteSpeed. **No Node.js apps, no Python services, no Docker, no persistent sockets.** Shared by five live sites; 40 entry processes; plan expires 2027-01-14. | Remote side is limited to static files + PHP + MySQL, and must stay portable. |

## 2. System overview

```mermaid
flowchart LR
    subgraph Device["Owner's phone / laptop"]
        B["Browser<br/>Syrion dashboard"]
    end

    subgraph Host["Hostinger (untrusted courier)"]
        S["Static dashboard<br/>(Next.js export)"]
        R["PHP relay API"]
        M[("MySQL<br/>encrypted envelopes,<br/>short TTL")]
        R --- M
    end

    subgraph PC["Owner's Windows PC (trusted)"]
        RT["Syrion Runtime<br/>(Python)"]
        L["Local dashboard<br/>127.0.0.1"]
        O["Ollama<br/>127.0.0.1:11434"]
        DB[("SQLite<br/>state + audit")]
        V["Obsidian vault<br/>(allowlisted dirs)"]
        RT --- O
        RT --- DB
        RT --- V
        L --- RT
    end

    C["Groq / Gemini<br/>(per-request approval)"]

    B -- "HTTPS" --> S
    B -- "HTTPS (E2E-encrypted payloads)" --> R
    RT -- "outbound HTTPS poll" --> R
    RT -. "approved requests only" .-> C
```

At home, the owner uses the **local dashboard** served by the runtime on `127.0.0.1` with full
streaming and no relay. Away from home, the owner uses the **remote dashboard** on Hostinger; the
runtime polls the relay outbound, so no inbound port on the home network is ever opened.

## 3. Trust boundaries

| Zone | Trust | Why |
|---|---|---|
| Runtime process on the PC | **Trusted** | Holds keys, enforces the Permission Gateway, verifies approvals, writes the audit log. |
| Owner's authenticator (passkey) | **Trusted** | The only thing that can produce a valid approval signature. |
| Browser running the dashboard | Partially trusted | Renders requests and collects approvals; its code is served by an untrusted host (see THREAT_MODEL T-03). |
| Hostinger relay, database, files | **Untrusted** | Shared hosting, one OS account across five sites (two WordPress installs). Treated as a courier that may be read or modified. |
| LLMs (local and cloud) | **Untrusted output** | Model output is a proposal, never an authorization. |
| Documents, notes, web pages, transcripts | **Untrusted input** | May contain prompt injection; cannot create or widen approvals. |
| Cloud AI providers | Third party | Receive only what the owner approved, per request. |

**Core rule:** authorization is decided only inside the runtime, from a passkey signature over the
exact operation. Nothing the relay, a model, or a document says can grant permission
([ADR-0004](decisions/0004-passkey-signed-approvals.md)).

## 4. Components

### 4.1 Syrion Runtime (local, Python)

One process, organized as internal packages with strict import boundaries. The tray is a second
small process. Fixed programs such as `git` run as child processes with checked arguments. Voice
runs in a worker thread of the runtime, one request at a time (ADR-0051).

| Package | Responsibility |
|---|---|
| `api` | FastAPI app on `127.0.0.1` for the local dashboard: REST + WebSocket streaming, Host/Origin validation. |
| `chat` | Chat history in SQLite and the context sent with each message; the streaming socket is in `api` (ADR-0020). |
| `gateway` | Permission Gateway: operation canonicalization, approval lifecycle, signature verification, atomic consumption, emergency stop. |
| `audit` | Append-only, hash-chained audit log in SQLite. |
| `llm` | LLM Router, provider adapters (Ollama, Groq, Gemini), model registry, health, circuit breakers, usage/cost tracking. Each cloud request needs a consumed `cloud.chat` approval (ADR-0021, ADR-0022) and is counted against its model's daily limits before it goes (ADR-0023). |
| `credentials` | API keys in Windows Credential Manager, never shown in logs or output (ADR-0021). |
| `agents` | Agent registry (each agent's tool allowlist, enforced by the gateway), LangGraph orchestration with tracing off, and the Agent center's activity (ADR-0036). The Developer agent checks the repositories project notes name, offline through git, after a PC approval (ADR-0046). The Productivity agent gathers each project note's Next list on the Tasks page and moves an item to the note's Done list after a passkey (ADR-0047). The Research agent answers a question from Chat search with the local model, asks a cloud model with only the question on request, and saves a research note after a passkey (ADR-0048). The Business Intelligence agent counts the week from Syrion's own records on the Insights page and saves them as a note after a passkey (ADR-0049). The Learning agent shows study plan progress on the Learning page, ticks a step after a passkey, and quizzes the owner on one note with the local model (ADR-0050). Agents call `llm` and `tools` only through public interfaces. |
| `brief` | The morning brief: a LangGraph graph that reads Job Finder's last results, the phone inbox, project notes and the dates and names in `02_Areas/Renewals.md` under standing switches, built on the first open each day and kept until midnight, with a Home banner for deadlines due within 7 days (ADR-0036, ADR-0037), and a count of inbox notes with a folder suggested today (ADR-0038), and the Websites section read again on every open (ADR-0039), and "Projects this week" with names and commit counts from the weekly review, also read on every open (ADR-0040), and "Applications" with counts by status only, read on every open (ADR-0041), and "Study this week" with the week's study plan topic names only, read on every open, with a Monday reminder (ADR-0042), and "Repos needing attention" with names and counts from today's repo status, read on every open (ADR-0046). |
| `websites` | The website check: the owner's list of sites, a once-a-minute timer that checks the ticked ones that are due, and a probe that loads only an https home page at a public address and reads its status line and certificate expiry (ADR-0039). |
| `mail` | The Mail agent (ADR-0064): the read-only Gmail sign-in (`syrion mail`), a 15-minute check of the decoy account, plain-text parsing, the rule checks for Suspicious mail, sorting and summaries by a local model, and the Mail page's store. |
| `receipts` | The Receipts agent (ADR-0065): cleaning an uploaded picture (Pillow, no EXIF kept), the background reader that gives waiting receipts to a local vision model, the rule checks, and the store behind the Receipts page and the relay's `receipts.*` messages. |
| `expenses` | The Expenses agent (ADR-0066): the period arithmetic (day, week, pay period, month) and the report over confirmed CAD receipts behind the Expenses page, its CSV download and the relay's `expenses.report` message. |
| `calendar_agent` | The Calendar agent (ADR-0067): the decoy account's calendar sign-in and Calendar API calls, turning a typed line into a suggestion with a local model, the clash check, the `calendar.add_event` and `calendar.remove_event` tools, the background step that runs approved cards, and the store behind the Calendar page, `syrion calendar` and the relay's `calendar.*` messages. |
| `tools` | Allowlisted tool registry. Each tool declares a parameter schema, risk tier, data classes, reversibility, and an executor that runs only with a consumed approval. The files, Obsidian, Job Finder and project adapters are here, as is opening listed apps from the owner's own message (ADR-0056, ADR-0057). |
| `search` | Chat search: the index, embeddings, retrieval, citations and its standing switches (ADR-0033, ADR-0054). |
| `voice` | Speech to text, spoken replies and the wake listener (§10). |
| `auth` | Passkeys, sessions and one-time enrollment codes (ADR-0013). |
| `desktop` | The tray and stop hotkey (ADR-0016), start at sign-in, and running with no window (ADR-0060). |
| `hardware` | CPU/RAM/GPU/VRAM/disk monitoring (NVML, `psutil`). The resource guard that uses it sits in `llm` (ADR-0019). |
| `relay_client` | Outbound polling, end-to-end envelope encryption, device-token auth. |
| `storage` | SQLite access, migrations, daily backups and restore at the PC (ADR-0052). |
| `cli`, `wizard`, `doctor`, `config_file`, `updater` | The `syrion` command: setup (ADR-0060), checks (ADR-0055), settings as a file (ADR-0061) and updates (ADR-0062). Every command is in [COMMANDS.md](COMMANDS.md). |

### 4.2 Dashboard (Next.js static export)

One codebase, two deployments: served by the runtime on `127.0.0.1`, and as static files on
Hostinger. It is a client-side application (`output: 'export'`) — no server rendering, because the
host has no Node runtime. A transport layer picks the local API (REST + WebSocket) or the relay
(polling) without changing feature code.

### 4.3 Relay (PHP, Hostinger)

A small, framework-free PHP 8.2 API ([ADR-0003](decisions/0003-plain-php-relay.md)). It
authenticates the owner (passkey login, session cookie) and the runtime (device token), and stores
opaque encrypted envelopes in short-lived queues:

| Queue | Direction | Content (encrypted) |
|---|---|---|
| `inbox` | browser → runtime | Commands, chat messages, approval signatures, emergency stop |
| `outbox` | runtime → browser | Response chunks, approval requests, events |
| `status` | runtime → browser | Latest status snapshot (overwritten, not queued) |

Envelopes are deleted after acknowledgement or TTL expiry (15 minutes; status 10). The relay never
sees plaintext ([ADR-0005](decisions/0005-end-to-end-relay-encryption.md)) and cannot authorize
anything. It never registers passkeys or pairs devices: the runtime pushes both
([ADR-0024](decisions/0024-relay-design-and-webauthn-library.md)). Routes, limits and errors are in
[services/relay/README.md](../services/relay/README.md).

### 4.4 Contracts

FastAPI generates OpenAPI for the local API; TypeScript types are generated from it. Relay
envelope formats are defined as JSON Schema in `packages/contracts/relay`, with shared test vectors,
and validated in PHP (5a), Python (5b) and TypeScript (5c). Pairing and the envelope keys are in
[ADR-0025](decisions/0025-relay-pairing-and-envelope-keys.md). The schema is the single source of truth across all three languages.

## 5. Key flows

### 5.1 Local conversation (no approval needed)

The owner types a message → the router picks the configured local model → Ollama streams a reply.
A direct conversation with a local model does not leave the PC and needs no approval.

### 5.2 Agent-initiated operation (approval required)

```mermaid
sequenceDiagram
    participant A as Agent
    participant G as Permission Gateway
    participant U as Owner (dashboard + passkey)
    participant T as Tool executor
    A->>G: propose OperationRequest (tool, target, params, scope)
    G->>G: validate schema, path policy, classification, stop flag
    G->>U: approval card (all 12 fields) + challenge = bundle hash of the selected ops
    U->>G: passkey assertion over the bundle hash (or deny)
    G->>G: verify signature, expiry, nonce; mark consumed atomically
    G->>T: execute the frozen, approved operation only
    T-->>G: result
    G->>G: audit: proposed, approved, executed, result hash
    G-->>A: result
```

The tool executes the **frozen operation that was approved**, not arguments re-supplied by the
agent. Any change produces a different hash and therefore needs a new approval.

### 5.3 Cloud escalation

If a local model cannot do a task (context too large, capability missing, quality insufficient),
the router **stops and explains why**. The owner can approve one cloud request — the card shows
provider, model, exact payload, included files, purpose, and cost estimate — or decline and
continue locally. There is no automatic fallback between providers
([ADR-0009](decisions/0009-local-first-routing-no-silent-fallback.md)). Chat's default, Auto, picks the
best local model that fits now before each message is sent, never a cloud one
([ADR-0063](decisions/0063-chat-auto-model.md)). In the chat, a failure
offers other models as buttons and each cloud choice makes a new card
([ADR-0022](decisions/0022-cloud-transmission-cards.md)). A model whose daily limit or spending cap
is used up is refused the same way, before the card where possible, and the owner picks another
([ADR-0023](decisions/0023-cloud-usage-and-limits.md)).

### 5.4 Remote use through the relay

The runtime polls about every 2 s while a remote session is active, backing off to about 30 s when
idle. Long-polling is avoided because each held request occupies one of the 40 entry processes
shared with five live sites. Replies arrive in chunks rather than token by token; full streaming is
available only on the local dashboard.

## 6. Local runtime on Windows

- Runs as the owner, not elevated, started at sign-in with no window by shortcuts in the Startup
  folder (ADR-0060). A dedicated standard account with its own ACLs (ADR-0017) is optional and not
  applied on the owner's PC ([audit finding F-01](audits/2026-12-05-security-audit.md)).
- **Filesystem access is enforced by the gateway's path policy** (ADR-0014), and also by NTFS ACLs
  when the separate account is used: canonical paths only, inside roots the owner adds with
  `syrion roots add`, checked on the opened handle so a symlink, junction, hard link or short name can't
  lead elsewhere, and checked again just before execution. RESTRICTED roots and the runtime's data
  folder are never readable.
- Secrets are stored in Windows Credential Manager under the account that runs Syrion, outside any
  folder a tool can read.
- No general shell tool. Commands exist only as specific allowlisted tools with fixed executables
  and validated arguments, run without a command shell and with the runtime's own permissions.
- **Resource guard:** before loading a model, check free VRAM and RAM. One large model loaded at a
  time (`OLLAMA_MAX_LOADED_MODELS=1`, short `keep_alive`), and work is queued or refused gracefully
  when resources are short. Containers are not relied on as a security boundary.

## 7. AI provider architecture

| Priority | Provider | Role | Default |
|---|---|---|---|
| 1 | Ollama (local) | Conversation, private data, local RAG, agent reasoning | On |
| 2 | Groq | Fast cloud inference when approved | Off until a key is configured; per-request approval |
| 3 | Gemini | Larger context and specialist tasks when approved | Off until a key is configured; per-request approval |

The **LLM Router** is the only code that talks to providers. Its responsibilities: provider and
model registration, capability metadata (context window, tool calling, structured output, vision),
health checks, context-window validation, streaming, timeouts, bounded retries, rate-limit and
quota handling, circuit breakers, normalized errors, and usage/cost tracking.

**Model selection is evidence-based.** Candidates (`qwen3:4b`, `gemma3:4b`, `qwen3:8b`, and the
installed `llama3.1:8b`) are benchmarked on this machine — tokens/s, time to first token, VRAM/CPU
split at 4k/8k/16k context, tool-call and JSON compliance — with normal desktop apps open. Results:
[`docs/benchmarks/`](benchmarks/). **Default: `qwen3:4b` at 8k context** (~100 tok/s, fully on GPU,
passes tool and JSON checks). `qwen3:8b` is offered for short-context quality; above ~7 GiB models
spill to CPU and slow down 2–4×.

**The resource guard (ADR-0019)** runs before every local model load. It reads free VRAM and RAM
fresh and asks Ollama what is loaded. A model that is already loaded, or fits with a 0.5 GiB margin,
is sent; otherwise the request is refused with `insufficient_resources`, naming the models that fit.
If the GPU or RAM can't be read, the load is refused. It never picks another model by itself.

SDKs (pinned in `pyproject.toml`): Google's `google-genai` for
Gemini; Groq's official `groq` SDK; Ollama's REST API.

## 8. Data

| Store | Location | Contents |
|---|---|---|
| SQLite (runtime) | PC, runtime data dir | Conversations, tasks, approvals, audit log, model registry, usage, settings |
| Search index | PC, `syrion.db` | Chat search passages (FTS5) and their embeddings from the sources switched on: notes, past chats, Job Finder, code projects, mail (ADR-0033, ADR-0054, ADR-0064) |
| Mail | PC, `syrion.db` | The decoy Gmail's messages as plain text with their verdicts, categories and summaries, kept 30 days by default; never in backups (ADR-0064) |
| Receipts | PC, `syrion.db` | Each receipt's cleaned JPEG, what was read, the owner's corrections and its status; amounts in cents; kept in backups (ADR-0065) |
| Expenses settings | PC, `syrion.db` (`runtime_meta`) | The period shown first, the week's first day, the pay schedule and budgets; totals are worked out from receipts, never stored; kept in backups (ADR-0066) |
| Calendar events | PC, `syrion.db` (`calendar_events`, `runtime_meta`) | Suggestions and events Syrion added, their status and card, the Syrion calendar's id and the calendars checked for clashes; kept in backups. The events themselves live in Google, in the decoy account's Syrion calendar (ADR-0067) |
| MySQL (relay) | Hostinger | Owner credential public keys, sessions, device token hash, encrypted envelopes with TTL |
| Obsidian vault | PC, owner-chosen path | The owner's notes; agents read and write it with approval; Chat search, the morning brief and other owner-set switches only read it |

Classification: **PUBLIC**, **PRIVATE**, **RESTRICTED**. RESTRICTED content is never readable by
agents. PRIVATE content needs approval for every read, except under the standing switches and lists
the owner turns on (SECURITY §2), and separate approval before any cloud transmission. See
[SECURITY.md §6](SECURITY.md#6-data-classification).

## 9. Integrations

**Obsidian** (Phase 6, ADR-0029): the owner sets the vault at the PC with `syrion vault set`, which
adds it as a PRIVATE root and its `99_Restricted` as a RESTRICTED root. One short note per project
in `03_Projects` is the source of truth; phone notes land in `00_Inbox\Mobile`. Since 6a the
dashboard's Notes page talks over `/api/notes/ws` to an in-process notes agent, which proposes
`obsidian.search` and `obsidian.read_note` (R0) through the gateway and returns each approved result
only to that page. Settings → Sources switches the vault, Groq and Gemini off at once; on needs a PC
passkey. Since 6b-1 (ADR-0030) the same agent proposes `obsidian.create_note`, `obsidian.edit_note`
and `obsidian.move_note` (R1, approved on the PC only). Their cards show the exact new text or each
removed and added piece; nothing is overwritten, an edit is refused if the note changed since it
was read, and the note is first backed up to `note-backups` in the data folder for 30 days. Indexing for RAG covers
approved folders only, with source citations and classification filtering.

**Job Finder** (Phase 8): stays a separate application. Since 8a-1 (ADR-0031) the owner sets the
clone at the PC with `syrion jobs set`, and the Jobs page talks over `/api/jobs/ws` to an in-process
jobs agent, which proposes `jobfinder.read` (R0). Once approved, it fetches GitHub's `main` into the
clone's `origin/main` and reads `data/matches.json` from that commit through git, so the owner's
files are never changed; if the fetch fails it reads the last copy fetched and says why. The page
shows the morning brief (also on Home, from memory) and every match. Since 8a-1b a paired phone does
the same through the relay: it asks for the card with sealed `jobs.*` requests, approves it with its
own passkey, and takes the matches in pages that each fit one sealed message. The adapter also reads
the newest daily report in `reports/` and the study guides. Since 8b-4 (ADR-0045) "Start a fresh
run" on the PC proposes `jobfinder.run` (R2): once approved it asks api.github.com, with the owner's
fine-grained token from Credential Manager, to dispatch the fixed `daily.yml` on `main` for the
clone's GitHub origin, unless a run is going or 3 were started in the last 24 hours. Job Finder's
own agents run in GitHub Actions outside Syrion's gateway; that boundary is documented, not hidden.
Syrion never applies to jobs.

## 10. Voice (ADR-0051, ADR-0058, ADR-0059)

Push-to-talk in the PC's own dashboard → 16 kHz WAV made in the browser → `POST
/api/voice/transcribe` → Silero VAD + faster-whisper on the CPU, in memory → the words go into the
message box for the owner to check and edit → Send → the same router, agents and gateway as typed
input. Replies are read aloud by Piper through `POST /api/voice/speak`, on a button or after a
spoken message, as chosen in Settings → Voice. No audio is kept, a recording indicator is visible,
and size and duration are limited. Voice is never an authentication factor; approvals still need the
passkey. It runs in the runtime's process, in a worker thread, one request at a time. While voice is
on, a gold voice orb above the messages shows whether Syrion is waiting, listening, thinking or
speaking, following the reply's sound through a Web Audio analyser in the browser. Hands-free (an
amendment to ADR-0051) is a second choice next to Talk: while it is on, the browser tells speech
from silence, sends the first seconds of each bit of speech to the same transcribe route to look for
"Syrion", and sends the message by itself after the owner's pause; tools and cloud requests still
need their cards.

**Wake by voice** (ADR-0058) is a separate switch, off by default. While it is on, the runtime itself
listens to Windows' default microphone with no page open, checks the first 3 s of each bit of speech
in memory for "Syrion", and opens Chat with Hands-free on. It keeps no audio or words and is quiet
during an emergency stop.

**On a paired phone** (ADR-0059) Talk, Read aloud and Hands-free use the phone's microphone and
speaker and the PC's models. The sound goes through the relay end-to-end encrypted; the relay sees
only the number and size of the messages.

## 11. Technology stack

| Layer | Choice | Notes |
|---|---|---|
| Dashboard | Next.js (App Router, static export), strict TypeScript, Tailwind CSS, shadcn/ui | Static export because the host has no Node runtime |
| Local API / runtime | Python 3.13 (pinned with uv), FastAPI, Pydantic, SQLite + Alembic | [ADR-0008](decisions/0008-python-version-pin.md) |
| Orchestration | LangGraph (since Phase 7) under the Permission Gateway, LangSmith tracing forced off | [ADR-0036](decisions/0036-agent-framework-and-morning-brief.md) |
| Voice | faster-whisper with Silero VAD, Piper | [ADR-0051](decisions/0051-voice.md) |
| Relay | PHP 8.2 or later, PDO/MySQL, minimal Composer dependencies | [ADR-0003](decisions/0003-plain-php-relay.md) |
| Auth | WebAuthn passkeys: `webauthn` in Python, `passkeys-php` on the relay, `@simplewebauthn/browser` | [ADR-0004](decisions/0004-passkey-signed-approvals.md), [ADR-0024](decisions/0024-relay-design-and-webauthn-library.md) |
| Crypto (relay E2E) | X25519 + HKDF + AES-256-GCM (WebCrypto in browser, `cryptography` in Python) | [ADR-0005](decisions/0005-end-to-end-relay-encryption.md) |
| Testing | pytest, Node test runner, Playwright + axe-core, PHPUnit | |
| CI | GitHub Actions, least-privilege tokens | [ADR-0001](decisions/0001-repository-and-workflow.md) |

Every dependency is justified when added, pinned, and scanned. Technologies are not added for
popularity.

## 12. Repository structure

```
syrion/
├── apps/dashboard/              Next.js static export, with its Playwright tests in e2e/
├── services/
│   ├── runtime/                 Python local runtime: src/syrion_runtime/ (§4.1), tests/
│   └── relay/                   PHP relay (portable to any PHP 8 host)
├── packages/contracts/          OpenAPI + JSON Schemas → generated types
├── docs/                        this documentation, decisions/, audits/, benchmarks/
├── scripts/                     benchmark/, ci/, windows/ (the optional account's permissions)
└── .github/workflows/           CI and the relay deploy
```

The brief's separate `llm-router` and `agent-engine` services are packages inside the runtime: one
process is simpler to secure and deploy, and the package boundaries still keep them independent.

## 13. Known limitations

- Remote use requires the PC to be on and the runtime running; the dashboard says so clearly when
  it is offline.
- Remote responses are chunked, not token-streamed.
- E2E encryption protects data on the relay, but the dashboard code itself is served by the
  untrusted host. A host-level attacker could serve modified JavaScript. This is mitigated, not
  eliminated (THREAT_MODEL T-03).
- Local model quality and speed are bounded by about 3 GB of free VRAM.
- Groq's free quota is shared with the owner's other projects (Job Finder, pamangan.com).
