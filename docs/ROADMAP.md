# Syrion Roadmap

**Status:** Phases 0–9 complete; Phase 10 built, with the installer and second-PC test postponed · **Last updated:** 2026-12-19

Each phase ships on short-lived branches through pull requests. A phase is complete only when its
exit criteria pass, including its security tests ([SECURITY.md §15](SECURITY.md#15-required-security-tests)).
Estimates are in focused working sessions and are rough.

| Phase | Release | Theme | Est. sessions |
|---|---|---|---|
| 0 | — | Discovery and architecture | 1–2 |
| 1 | v0.1 | Foundation | 3–4 |
| 2 | v0.2 | Security and permissions | 4–5 |
| 3 | v0.3 | Local AI | 3 |
| 4 | v0.4 | Cloud AI | 2–3 |
| 5 | v0.5 | Remote dashboard and deployment | 4–5 |
| 6 | v0.6 | Obsidian | 3 |
| 7 | v0.7 | Specialized agents | 5+ |
| 8 | v0.8 | Job Finder | 1–2 |
| 9 | v0.9 | Voice | 3–4 |
| 10 | v1.0 | Stability and release | 3–4 |

The order follows the master prompt, with one change: the **remote relay comes after cloud AI**,
because the gateway and router must exist before anything can be reached remotely. Releases were
renumbered so each phase has one version.

A second change (2026-12-01): **Job Finder part 8a comes right after Part 6b**, before 6c, 6d and
Phase 7. It only reads Job Finder's data, works like the Notes page, and is useful every day. The
build order is 6b → 8a → 6c → 6d → 7 → 8b → 9 → 10.

A third change (2026-12-02): **Part 6d comes right after 8a**, so Chat can answer from the
owner's data, under a standing permission per source ([ADR-0033](decisions/0033-chat-search-standing-permission.md)).
The build order is now 6b-1 → 8a → 6d → 6c → 6b-2 → 7 → 8b → 9 → 10.

---

## Phase 0: Discovery and architecture

- [x] Inspect the workspace, toolchain, hardware and existing repositories
- [x] Give Syrion its own repository (it previously sat inside the pamangan.com repo)
- [x] Inspect Job Finder
- [x] Confirm Hostinger constraints (from earlier verified deployments)
- [x] ARCHITECTURE, SECURITY, THREAT_MODEL, ROADMAP, DEPLOYMENT, decision records
- [x] Ollama benchmarks on this machine → [`benchmarks/2026-11-28-ollama.md`](benchmarks/2026-11-28-ollama.md); default `qwen3:4b`
- [x] Private GitHub repository [`JPTWeb01/syrion-personal-assistant`](https://github.com/JPTWeb01/syrion-personal-assistant) created and pushed
- [x] Branch ruleset for `main` created (2026-11-28). GitHub does not enforce it on a private
  repository without a paid plan; see [ADR-0001](decisions/0001-repository-and-workflow.md).

**Exit:** docs reviewed and merged, benchmark results recorded, default local model proposed.

## Phase 1: Foundation (v0.1)

- Monorepo layout (ARCHITECTURE §12), editor config, lint and format (Ruff, ESLint, Prettier).
  PHP tooling moves to Phase 5, when the relay is written; npm workspaces instead of pnpm
- `services/runtime`: uv project pinned to Python 3.13, FastAPI skeleton on 127.0.0.1, settings
  model, SQLite + Alembic, health endpoint, structured logging with redaction
- `apps/dashboard`: Next.js static export, strict TypeScript, Tailwind and shadcn/ui, a design
  system (tokens, type scale, spacing, light and dark themes, reduced motion), responsive app shell
  (mobile-first navigation, semantic landmarks), and labelled demo-data states
- `packages/contracts`: OpenAPI → TypeScript generation
- CI: lint, typecheck, tests, build, migration check, dependency audit, secret scan, SBOM
- `.env.example`, contributor docs

**Exit:** CI green; the dashboard passes axe (WCAG 2.2 AA) at 360/768/1280/1920 px; no
horizontal scroll on mobile.

## Phase 2: Security and permissions (v0.2)

- Permission Gateway: OperationRequest, RFC 8785 canonicalization, approval state machine, atomic
  consumption
- Local passkey registration and login; passkey-signed approvals
- Approval cards (single and multi-item), risk tiers, provenance
- Tool registry with schemas and path policy; first tools: `files.read`, `files.list` (allowlisted
  roots)
- Hash-chained audit log, `audit verify`, audit center UI
- Emergency stop (UI, tray, hotkey), persisted flag, passkey resume
- Runtime Windows account and ACL setup script

**Exit:** S-01 to S-03, S-05 to S-09 and S-13 to S-15 pass; S-10 and S-11 pass for what exists
in this phase (file text, logs, the dashboard bundle). S-10 is completed in Phase 6, S-11's relay
storage and S-12 in Phase 5. Evidence: [SECURITY.md §15](SECURITY.md#15-required-security-tests).
**No agent execution is built until this phase passes.**

## Phase 3: Local AI (v0.3)

- LLM Router: provider interface, model registry with capability metadata, health, timeouts,
  retries, circuit breaker, normalized errors, usage tracking
- Ollama adapter (streaming, tools, structured output); default model from the Phase 0 benchmarks
- Resource guard and hardware monitor (NVML, psutil); system status panel with **real** values
- Command interface: streaming chat, history, model indicator

**Exit:** router and adapter tests pass; the resource guard refuses loads when VRAM is too low; the
UI shows no fabricated metrics.

**Exit check (2026-11-29): passed.**
- [x] Router and adapter tests pass: `services/runtime/tests/llm` (registry, router, breaker, Ollama
  adapter, CLI) and the chat tests in `tests/chat`, all through a fake Ollama. An optional live
  check runs with `SYRION_OLLAMA_TESTS=1`.
- [x] The resource guard refuses loads when VRAM is too low:
  `test_a_model_that_does_not_fit_is_refused_with_the_numbers`, the unreadable GPU and RAM tests,
  `test_router_refuses_before_sending_and_never_swaps_the_model`, and the chat refusal test that
  stores nothing (ADR-0019, ADR-0020).
- [x] The UI shows no fabricated metrics: the system panel shows real readings or "Unavailable"
  (ADR-0019). The only sample content left is the agent list on Home and Agents, labelled
  "Demo data", which holds no metrics and is replaced in Phase 7. (Replaced by the real Agent
  center in Part 7a, ADR-0036.)

## Phase 4: Cloud AI (v0.4)

- [x] 4a: Groq and Gemini adapters through the router (official SDKs, versions checked when
  added), API keys in Credential Manager, cloud models refused until approved (ADR-0021)
- [x] 4b: cloud transmission cards approved with a passkey, PRIVATE never to Gemini's free tier,
  RESTRICTED never to any cloud, no retries, and after a failure the owner picks another model
  (ADR-0022)
- [x] 4c: every send counted before it goes, daily limits per model a tenth below the free
  tier's, a $0 spending cap, `syrion cloud limits` at the PC, and the Usage page (ADR-0023)

- [x] **Exit:** S-04 passes; tests prove that a provider failure never triggers another provider
  (`gateway/test_cloud.py`, `test_s04_*`).

## Phase 5: Remote dashboard and deployment (v0.5)

- [x] 5a: PHP relay, tested locally and not yet deployed: passkey login from keys the runtime
  pushes, sessions, a hashed device token, ciphertext inbox/outbox/status queues with TTLs and a
  purge job, rate limits, security headers, the envelope schema and vectors in
  `packages/contracts/relay`, CI on PHP 8.2/8.4 × MySQL 8.4/MariaDB 11.4 (ADR-0024)
- [x] 5b: the runtime's relay client, tested against a simulated phone: pairing by QR code with a
  code typed on the PC and a passkey for the phone, X25519/HKDF/AES-256-GCM envelopes, polling
  (off by default; `syrion relay setup|enable|disable`), remote chat, approvals, stop and status,
  and a Paired devices panel in the local dashboard (ADR-0025)
- [x] 5c: the browser side, tested against a fake relay at phone size: one build that is local on
  loopback and remote elsewhere, the `/pair` page (X25519 and a passkey per phone), a relay
  transport in WebCrypto for chat, approvals, stop and status, only derived non-extractable keys
  in IndexedDB, PC offline / relay unreachable / clock wrong / unpaired states, and crypto vectors
  shared with the runtime (ADR-0026)
- 5d: deploying to `syrion.josepaulotimbang.com` (ADR-0027)
  - [x] Part A, in code: a manual deploy workflow from main through a protected environment
    (rsync over SSH with a pinned host key, migrate, smoke test, every file hashed), `.htaccess`
    and the release manifest written at build time, the integrity monitor against the GitHub
    release (THREAT_MODEL T-03), remote approve and resume refused while unverified, R2 local-only
    by default (`syrion relay r2`, `syrion relay check`), MariaDB 11.8 in CI
  - [x] Part B: the server (subdomain, database, `config.php`, SSH key, the `relay-production`
    environment and its secrets, cron)
  - [x] Part C (2026-12-01): the first deploy, with the site matching the release manifest
    (`syrion relay check` reports ok), and a phone paired that reached status, chat and the
    emergency stop through the relay. A remote approval waits for something that makes approval
    requests (cloud keys or Phase 7 agents)
  - [x] Part D (2026-12-01): PHP 8.4 on the host, ahead of the end of PHP 8.2 support
    (2026-12-31); the deploy's relay tests now run on 8.4 to match
  - [x] Part E (2026-12-01): relay load measured →
    [`benchmarks/2026-12-01-relay.md`](benchmarks/2026-12-01-relay.md); an active phone stays
    invisible against the host's baseline, and the polling intervals stay as they are
  - [x] T-03 reassessed (2026-12-01, ADR-0028): the browser client stays, R2 stays on the PC
- [x] The last exit check: an approval made with the phone's passkey, end to end (chat from the
  phone already works); proven from the audit log

**Exit:** S-12 passes; end-to-end remote chat and approval from a phone; relay load measured;
T-03 reassessed.

## Phase 6: Obsidian (v0.6)

Split into four parts by [ADR-0029](decisions/0029-obsidian-vault-and-note-tools.md): one short
note per project in the vault is the source of truth, code repositories are never indexed, and each
source has its own switch.

- [x] Part 6a (2026-12-01): `syrion vault set/show/clear`, note classification (folder,
  frontmatter, secret patterns), the R0 tools `obsidian.search` and `obsidian.read_note`, the notes
  agent and the dashboard's Notes page, Settings → Sources and `syrion sources` (vault, Groq,
  Gemini), S-10 and S-14 tests on vault content
- [x] Part 6b-1 (2026-12-01): create, edit and move notes (R1, approved on the PC only, exact text or pieces
  against the note's hash so a Syncthing change is never overwritten), backups in the data folder
  kept 30 days with `syrion notes backups/restore`, New note, Edit and Move buttons on the Notes
  page ([ADR-0030](decisions/0030-note-writes-backups-and-pc-only-approval.md))
- [x] Part 6b-2 (2026-12-02): refresh a project note from its repository (README, roadmap and the
  last 20 commit messages from `HEAD` through git, read-only, behind an approval card, drafted by
  the local model and written through a PC-only edit card), `syrion projects set/show/clear`, the
  `code` source, and New note's project template
  ([ADR-0035](decisions/0035-project-note-refresh-from-the-repository.md))
- [x] Part 6c ([ADR-0034](decisions/0034-importing-chatgpt-and-claude-chats.md)): `syrion import
  chats` for ChatGPT and Claude exports into `05_Archive\AI Chats`, with their switches off by
  default
- [x] Part 6d ([ADR-0033](decisions/0033-chat-search-standing-permission.md)): Chat searches the
  owner's data under a standing permission per source ("Chat may search this", passkey on the PC,
  90 days), local index and embeddings, answers with sources, local model first
  - [x] 6d-1: the switches, the index over vault notes and past chats, search-then-answer in Chat
    with sources, the phone switch
  - [x] 6d-2: Job Finder's matches, newest lesson and study guides in the index

**Exit:** S-10 and S-14 pass on vault content; RAG answers cite their sources.

## Phase 7: Specialized agents (v0.7)

- [x] Part 7a ([ADR-0036](decisions/0036-agent-framework-and-morning-brief.md)): the agent
  registry with a tool allowlist per agent enforced by the gateway; LangGraph adopted under the
  gateway, tracing off; the Agent center (status, allowed tools, tasks, history, errors); the
  morning brief (new job matches, `00_Inbox\Mobile`, each project's top "Next" item) on Home and
  the phone, behind standing switches
- [x] Part 7b ([ADR-0037](decisions/0037-deadlines-in-the-morning-brief.md)): deadlines in the
  brief from `02_Areas\Renewals.md` (dates and names only, amounts cut out) under their own
  switch, due within 30 days or overdue, and a red Home banner on the PC and the phone for
  anything due within 7 days; a "Use renewals template" button on the Notes page
- [x] Part 7c ([ADR-0038](decisions/0038-sorting-the-phone-inbox.md)): phone inbox sorting on the
  Notes page: one PC-only card reads `00_Inbox\Mobile`, the local model suggests a folder for each
  note (simple word rules if it isn't running), and each move is its own card, approved together
  or one by one; the brief counts the notes with a suggested folder
- [x] Part 7d ([ADR-0039](decisions/0039-website-check.md)): a Websites page on the PC: sites added
  with a passkey, ticked or not, checked every 15 minutes to once a day or with Check now; up, the
  response time and the padlock's days left, with the last 24 checks; a Websites section in the
  brief under its own switch and a red Home banner for a site that is down or a padlock with 7
  days or fewer
- [x] Part 7e ([ADR-0040](decisions/0040-weekly-project-review.md)): a weekly project review on
  the Notes page: one PC-only card reads the last 7 days of commit subjects for each project note
  with a `repo:` line, the local model writes what changed (the plain list if it isn't running)
  beside each note's top Next item, saved as `04_Reviews/<week>.md` only on request; a "Projects
  this week" brief section under its own switch and a Monday reminder on Home
- [x] Part 7f ([ADR-0046](decisions/0046-developer-repo-status.md)): the Developer agent's repo
  status on a Developer page: one PC-only card checks each repository a project note names,
  offline through git, for its branch, changed and untracked files, unpushed commits, stashes and
  extra worktrees, with the ones needing a look first; a "Repos needing attention" brief section
  under its own switch with names and counts only
- [x] Part 7g ([ADR-0047](decisions/0047-productivity-tasks.md)): the Productivity agent's Tasks
  page: one PC-only card gathers the open items under each project note's Next heading, dated ones
  first; Mark done moves an item to the note's Done list with today's date, renumbering the rest,
  after a passkey approval and a backup; the brief now also reads `Next (…)` headings
- [x] Part 7h ([ADR-0048](decisions/0048-research-agent.md)): the Research agent's page: a
  question is answered from the owner's notes and chats under the Chat search switches by the local
  model alone, citing its sources, with no card; Ask the cloud too sends only the question after
  the chat's cloud card; Save as note writes a new note in `04_Resources/Research` after a passkey
- [x] Part 7i ([ADR-0049](decisions/0049-insights-agent.md)): the Business Intelligence agent's
  Insights page: the last 7 days counted from Syrion's own records (website uptime and response
  times, applications by status, tasks done, commits per project, cards by agent, model use) with
  no model and no card; Save as note writes a new note in `04_Reviews` after a passkey
- [x] Part 7j ([ADR-0050](decisions/0050-learning-agent.md)): the Learning agent's page: one
  PC-only card counts the ticked steps in each study plan in `02_Areas/Career/Study`, shown as a
  percent by topic; Tick marks one step `[x]` after a passkey and a backup; Quiz me has the local
  model write up to 5 questions with hidden answers from one note the owner picks, writing nothing
- [x] The remaining agents below
- Agents: Productivity, Research, Career, Developer, Business Intelligence, Learning, each with
  its own tool allowlist
- Agent center UI: status, tasks, history, errors
- Owner's routine, each through the gateway (writes and moves need a passkey):
  - Morning brief: new job matches, notes waiting in `00_Inbox\Mobile`, each project's top
    "Next" item and upcoming deadlines, on Home and the phone
  - Deadline reminders from a `Renewals` note, 30 and 7 days ahead
  - Phone inbox sorting: suggests where each note in `00_Inbox\Mobile` belongs and moves it only
    after approval
  - Website check: daily, read-only look at the owner's public sites for uptime and certificate
    expiry, with no logins
  - Weekly project review: what changed in each project from its last commits, and what's next

**Exit:** S-08 and S-13 pass for every agent; each agent has tests for its tools and refusals.

## Phase 8: Job Finder (v0.8)

Job Finder stays a separate application and keeps working on its own; Syrion never applies to
jobs. Split in two (2026-12-01):

- [x] Part 8a (after Part 6b, ADR-0031): read-only, from GitHub's `main` through git without
  touching the clone's files
  - [x] 8a-1: `syrion jobs set/show/clear`, `jobfinder.read` (R0) for `data/matches.json`, the
    jobs agent, the Jobs page (brief, filters, full match cards with letters and interview prep),
    the brief on Home, the Job Finder source switch
  - [x] 8a-1b: the Jobs page and Home brief on the phone through the relay, paged under its
    32 KiB message limit, each load approved with the phone's passkey
  - [x] 8a-2: the newest report and the study guides, then Chat about matches
    - [x] 8a-2a: the newest report's lesson and search summary and the study guides, in the same
      approved read, on the Jobs page on the PC and the phone (guides paged), as plain text
    - [x] 8a-2b: Chat attachments (a match, today's top 20, a study guide, a vault note): local
      model first, Groq if picked and always PRIVATE, never Gemini's free tier (ADR-0032)
- [x] Part 8b (with Phase 7's Career agent)
  - [x] 8b-1 ([ADR-0041](decisions/0041-application-tracker.md)): application tracking in
    `02_Areas/Career/Applications`: "I applied" on a match (or a form) proposes a new note, an
    Applications page lists them with their status and a "Follow up?" tag after 14 days, a status
    change is an edit card with a backup, all approved on the PC; an "Applications" brief section
    with counts only
  - [x] 8b-2 ([ADR-0042](decisions/0042-study-plan.md)): skill gaps turned into a weekly study
    plan: one PC-only read of the week's best 30 matches' gaps (no job names), grouped into up to
    5 topics with small steps by the local model (counted tech names if it can't), saved as a new
    note in `02_Areas/Career/Study`; a "Study this week" brief section with topic names only and a
    Monday reminder
  - [x] 8b-3 ([ADR-0043](decisions/0043-interview-prep.md)): an interview prep page: "Prepare"
    on an interview logged from Job Finder reads that match's research in one PC-only card, lists
    the project notes, guide sections and study topics naming its tech stack (matched by Syrion,
    no model), and saves it as a new note in `02_Areas/Career/Interviews`; nothing in the brief
  - [x] 8b-3b ([ADR-0044](decisions/0044-hand-logged-interview-prep.md)): "Prepare" on an
    interview logged by hand asks for its tech stack and shows the matching projects and study
    topics in one PC-only card, saved the same way with empty question sections
  - [x] 8b-4 ([ADR-0045](decisions/0045-start-job-finder-run.md)): "Start a fresh run" on the
    Jobs page starts Job Finder's `daily.yml` on GitHub after a passkey, on the PC only, with a
    fine-grained token, no double starts and at most 3 in 24 hours

**Exit:** Job Finder is unchanged and still works on its own; adapter tests pass.

## Phase 9: Voice (v0.9)

Built on the PC's own dashboard only ([ADR-0051](decisions/0051-voice.md)):

- [x] Push-to-talk in Chat (click or hold), Silero VAD and faster-whisper `base.en` on the CPU,
  the transcript put in the message box to check and edit before Send, Piper reading replies
  aloud (a button on each reply, or by itself after a spoken message), each switchable in
  Settings → Voice
- [x] Audio limits (0.3–60 s, 16 kHz mono WAV, size checked while streaming), no temporary files
  at all (audio stays in memory), a recording indicator with the time left, Stop recording, Esc
  to cancel, Stop speaking, and refusal under the emergency stop
- [x] Models only from `syrion voice setup`, pinned by commit and SHA-256 and checked again on load
- [x] Choosing the microphone and speaker in Chat (Devices) and Settings → Voice, with a live
  microphone test; a device that isn't connected falls back to the Windows default
- [x] The LJ voice (public domain) with a calmer speaking style, and a gold voice orb in Chat that
  listens, thinks and speaks with it (switchable in Settings → Voice)
- [x] Hands-free next to Talk: say "Syrion", then the message, sent after a pause chosen in
  Settings → Voice (2 s by default), with an 8 s follow-up after each reply; tools still need cards

**Exit:** T-22 controls are tested; no raw audio is kept after processing.

## Phase 10: Stability and release (v1.0)

- [x] **10a, backup and restore** ([ADR-0052](decisions/0052-backup-and-restore.md)): a daily
  checked snapshot of Syrion's database in a folder the owner chooses at the PC (limited to the
  owner, kept away from file tools), the newest 14 kept, not encrypted by the owner's choice;
  `syrion backup create|list|verify|restore`, restore only with Syrion stopped and the old
  database kept; a read-only Backups card in Settings
- [x] **10b, security audit** ([report](audits/2026-12-05-security-audit.md)): every threat's
  controls checked against the code and tests, dependency, licence and secret scans run, the S-16
  evidence filled in, the tray log capped, and overstated claims corrected; the separate runtime
  account (F-01) is left for the owner to decide
- [x] **10c, performance and migration tests** ([report](benchmarks/2026-12-06-performance.md)):
  every page timed on five years of data at the owner's pace; the Agents page (1,047 → 110 ms)
  gets two indexes in migration 0015, search by meaning at the 20,000-passage cap (660–930 →
  31 ms) scores with numpy (ADR-0033); every migration tested down and back up on its own, and
  data written at 0014 kept through the upgrade with the audit log still verifying
- [x] **Code projects in Chat search** ([ADR-0054](decisions/0054-code-projects-search.md)): a
  "Code projects" switch, off by default, so Chat can answer questions about the owner's own
  stack and projects; the repositories project notes name are read offline from their last
  commit (overview, dependency files, docs, decision records, commit subjects), never source
  code or the working folder; migration 0016 keeps the existing index and its embeddings
- [x] **10d, `syrion doctor`** ([ADR-0055](decisions/0055-syrion-doctor.md)): one read-only
  command checks Python, Git, the data folder, the database revision, the audit chain, the
  emergency stop, backups, old database copies, Ollama and its models, the dashboard and voice,
  and prints the command that fixes each problem; `--json` for the installer; it is Phase 10's smoke test
- [x] **Opening apps** ([ADR-0056](decisions/0056-open-apps.md)): "open VS Code" in Chat or
  Hands-free opens an app the owner listed at the PC (`syrion apps add|list|remove|find`) at
  once, with no card; only the owner's own message in a fixed form, refused from the phone and
  during an emergency stop, every open audited
- [x] **Macro settings** ([ADR-0057](decisions/0057-apps-settings.md)): add apps from the Start
  menu or a pasted path, websites ("open YouTube"), documents and folders ("open budget"),
  from the dashboard with a passkey;
  choose the browser websites open in; a changed shortcut isn't opened
- [x] **Wake by voice** ([ADR-0058](decisions/0058-wake-word.md)): with the switch on (passkey in
  Settings, or `syrion voice wake on`), saying "Syrion" near the PC opens Chat in its own window
  with Hands-free on, or wakes Chat if it is already open; off by default, quiet while Hands-free
  listens and during an emergency stop, speech checked in memory and never kept
- [x] **Voice on the phone** ([ADR-0059](decisions/0059-remote-voice.md)): Talk, Read aloud and
  Hands-free on a paired phone, with its own microphone and speaker and the PC's speech models,
  end-to-end encrypted through the relay
- [x] **10e, setup wizard and start at sign-in** ([ADR-0060](decisions/0060-setup-and-start-at-sign-in.md)):
  `syrion setup` checks Python and Git, restores a backup or makes the database, builds the
  dashboard, pulls Ollama's models, offers voice and a backup folder, turns on start at sign-in
  and ends with `syrion doctor`; it can run again at any time, `--yes` for the installer.
  Syrion and its tray start at sign-in with no window, Start > Syrion opens Chat, and
  `syrion runtime start|quit|restart` runs and closes it
- [x] **10f, settings as a file** ([ADR-0061](decisions/0061-config-export-and-import.md)):
  `syrion config export` writes the settings as readable JSON with no secrets or data;
  `syrion config import` shows each change, asks, and only adds and sets. Passkey permissions
  are listed for the owner to turn on again. `syrion setup` offers it on a fresh PC
- [x] **10g, updates** ([ADR-0062](decisions/0062-syrion-update.md)): `syrion update` makes a
  backup, gets the new code as a fast-forward, runs only the steps the changes need and ends with
  `syrion doctor`; a failed step prints the way back. The upgrade guide is in DEPLOYMENT.md
- [x] **Final documentation**: the README, architecture, security, deployment and runtime documents
  describe Syrion as built; every command is in [COMMANDS.md](COMMANDS.md)
- [x] **Version 1.0.0**: the runtime, dashboard and contracts. Its GitHub release `v1.0.0` must not
  be marked latest: the runtime checks the phone site against the latest release (THREAT_MODEL
  T-03), which only the relay deploy makes

**Postponed by the owner (2026-12-19), not needed for v1.0:**

- Windows installer script (tools, code, `syrion setup --yes`)
- Second-PC test: a fresh install on another Windows PC restores from backup and passes
  `syrion doctor`. Until it is done, restoring on a different PC is unproven

**Exit:** `syrion doctor` passes on the owner's PC, backups verify, and the documentation matches what
is built. (Until 2026-12-19 the exit was the second-PC test above.)

---

## Workflow

- Trunk-based on `main`, with branches `feat/`, `fix/`, `security/`, `docs/`.
  [ADR-0001](decisions/0001-repository-and-workflow.md)
- Conventional Commits, Semantic Versioning, a GitHub release per phase.
- Every PR: tests, a review of its own diff, security notes, and doc updates when the architecture
  changes.
