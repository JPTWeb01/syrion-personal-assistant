# Architecture Decision Records

Short records of significant decisions: context, decision, consequences. A decision is changed by
adding a new record that supersedes the old one, never by rewriting history.

| ADR | Title | Status |
|---|---|---|
| [0001](0001-repository-and-workflow.md) | Own repository, monorepo, trunk-based workflow | Accepted |
| [0002](0002-untrusted-relay-outbound-polling.md) | Hostinger relay is an untrusted courier; runtime polls outbound | Accepted |
| [0003](0003-plain-php-relay.md) | Framework-free PHP relay | Accepted |
| [0004](0004-passkey-signed-approvals.md) | Approvals are passkey signatures verified on the PC | Accepted |
| [0005](0005-end-to-end-relay-encryption.md) | End-to-end encryption of relay payloads | Accepted |
| [0006](0006-multi-item-approval-cards.md) | Multi-item approval cards with exact, individually approved items | Accepted |
| [0007](0007-defer-langgraph.md) | Defer LangGraph to Phase 7 | Superseded by [0036](0036-agent-framework-and-morning-brief.md) |
| [0008](0008-python-version-pin.md) | Pin the runtime to Python 3.13 with uv | Accepted |
| [0009](0009-local-first-routing-no-silent-fallback.md) | Local-first routing with no silent provider fallback | Accepted |
| [0010](0010-remote-dashboard-domain.md) | Remote dashboard at syrion.josepaulotimbang.com | Accepted |
| [0011](0011-operation-canonicalization.md) | Canonical operations with rfc8785, integers only | Accepted |
| [0012](0012-audit-chain-format.md) | Hash-chained audit events, written in the same transaction | Accepted |
| [0013](0013-local-passkey-login.md) | Local dashboard login with passkeys, enrolled from the CLI | Accepted |
| [0014](0014-file-tool-path-policy.md) | File tools read through checked handles, inside roots the owner adds at the PC | Accepted |
| [0015](0015-emergency-stop.md) | A persisted emergency stop, checked inside every gateway transaction, resumed only with a passkey | Accepted |
| [0016](0016-tray-and-hotkey.md) | Tray icon and Ctrl+Alt+Shift+S hotkey on plain Win32, with no new dependency | Accepted |
| [0017](0017-runtime-account-and-acls.md) | The syrion-runtime account and its NTFS permissions, set by a script the owner runs | Accepted |
| [0018](0018-llm-router-and-ollama.md) | One LLM router with a model registry, same-model retries only, and Ollama on loopback | Accepted |
| [0019](0019-hardware-monitor-and-resource-guard.md) | Real hardware readings or "unavailable", and a resource guard that refuses loads without room and never swaps models | Accepted |
| [0020](0020-dashboard-chat.md) | Dashboard chat over a local WebSocket, history kept until the owner deletes it, every stop ends a reply at once | Accepted |
| [0021](0021-cloud-adapters-and-api-keys.md) | Groq and Gemini adapters with keys in Credential Manager, refused by the router until each message is approved | Accepted |
| [0022](0022-cloud-transmission-cards.md) | One passkey-approved card per cloud message, sent once, and the owner chooses after a failure | Accepted |
| [0023](0023-cloud-usage-and-limits.md) | Every cloud send counted before it goes, limits per model below the free tier's, and a refusal never reroutes | Accepted |
| [0024](0024-relay-design-and-webauthn-library.md) | The relay: ciphertext queues, a hashed device token, passkey login from keys the runtime pushes, and `report-uri/passkeys-php` | Accepted |
| [0025](0025-relay-pairing-and-envelope-keys.md) | Pairing a phone through the relay with a QR code, a code typed on the PC and a passkey of its own; envelope keys per direction | Accepted |
| [0026](0026-remote-dashboard-in-the-browser.md) | One dashboard build for the PC and the phone, a relay transport in WebCrypto, and only derived keys kept in the browser | Accepted |
| [0027](0027-relay-deploy-and-site-integrity.md) | Deploy the relay by hand from main, check the served site against the GitHub release, and keep high-risk approvals on the PC | Accepted |
| [0028](0028-no-packaged-client-for-remote-approvals.md) | Keep the browser-served remote dashboard; no packaged client for remote high-risk approvals yet | Accepted |
| [0029](0029-obsidian-vault-and-note-tools.md) | The Obsidian vault is the source of truth, read through a notes agent, with switches for each source | Accepted |
| [0030](0030-note-writes-backups-and-pc-only-approval.md) | Notes are created, edited and moved by approved exact text, backed up outside the vault, and approved only on the PC | Accepted |
| [0031](0031-job-finder-read-through-git.md) | Job Finder's matches are read from GitHub's main through git, without touching the clone's files | Accepted |
| [0032](0032-chat-attachments.md) | Chat attachments are fenced as untrusted data and always PRIVATE | Accepted |
| [0033](0033-chat-search-standing-permission.md) | Chat searches the owner's data under a standing permission per source | Accepted |
| [0034](0034-importing-chatgpt-and-claude-chats.md) | ChatGPT and Claude exports are imported at the PC as inert, secret-free notes behind switches that start off | Accepted |
| [0035](0035-project-note-refresh-from-the-repository.md) | A project note is refreshed from its repository's committed README, roadmap and commits, drafted by a local model, in two approved cards | Accepted |
| [0036](0036-agent-framework-and-morning-brief.md) | An agent registry with a tool allowlist per agent, LangGraph under the gateway with tracing off, an Agent center, and a read-only morning brief behind standing switches | Accepted |
| [0037](0037-deadlines-in-the-morning-brief.md) | Deadlines in the brief from one Renewals note, dates and names only, under their own switch, with a Home banner instead of a timer | Accepted |
| [0038](0038-sorting-the-phone-inbox.md) | Sorting the phone inbox: one PC-only read card, folders suggested by the local model (word rules without it), then one move card per note | Accepted |
| [0039](0039-website-check.md) | A read-only website check from the PC: https home pages only, public addresses only, sites added with a passkey, shown in the brief under its own switch | Accepted |
| [0040](0040-weekly-project-review.md) | The weekly project review: one PC card reads only the last 7 days of commit subjects, the local model summarises, saved only on request, names and counts in the brief | Accepted |
| [0041](0041-application-tracker.md) | The application tracker: a Career agent with no model logs "I applied" as a new note in 02_Areas/Career/Applications, status changes are edit cards with a backup, all on the PC, counts only in the brief | Accepted |
| [0042](0042-study-plan.md) | A weekly study plan: one PC-only R0 read of the week's Job Finder gaps (no job names), grouped into topics by the local model with Syrion's own counts, saved as a new note in 02_Areas/Career/Study, topic names only in the brief | Accepted |
| [0043](0043-interview-prep.md) | Interview prep: one PC-only R0 read of one Job Finder match's research for an interview logged from Job Finder, with the project notes, guide sections and study topics that name its tech stack matched by Syrion (no model), saved as a new note in 02_Areas/Career/Interviews, nothing in the brief | Accepted |
| [0044](0044-hand-logged-interview-prep.md) | Interview prep for an interview logged by hand: one PC-only R0 read whose only params are the tech stack the owner typed, matching the project notes, study topics and, only with Job Finder on, its study guides (never a match), saved like ADR-0043 with empty question sections | Accepted |
| [0045](0045-start-job-finder-run.md) | Start a fresh Job Finder run: one PC-only R2 card dispatches Job Finder's fixed `daily.yml` on `main` with no inputs, with a fine-grained GitHub token in Credential Manager, no double starts and at most 3 in 24 hours, only api.github.com contacted | Accepted |
| [0046](0046-developer-repo-status.md) | The Developer agent's repo status: one PC-only R0 card with no params checks each repository a project note names, offline through git without locks or hooks, keeping only the branch and counts for the day; names and counts only in the brief under its own switch | Accepted |
| [0047](0047-productivity-tasks.md) | The Productivity agent's Tasks page: one PC-only R0 card with no params gathers the open Next items of each project note, kept for the day; Mark done is a passkey `obsidian.edit_note` the agent builds from the note as read, moving the item to a dated Done list with a backup first | Accepted |
| [0048](0048-research-agent.md) | The Research agent: a question is answered under the Chat search switches by the local model alone, citing the passages it used, with no card; Ask the cloud too sends only the question on the chat's own card; Save as note writes a new note in 04_Resources/Research after a passkey | Accepted |
| [0049](0049-insights-agent.md) | The Business Intelligence agent: an Insights page counts the last 7 days from Syrion's own records (site checks, model use, cards by agent, tasks done, applications and commits as last loaded) with no model, no card and no new store; Save as note writes a new note in 04_Reviews after a passkey, never overwriting | Accepted |
| [0050](0050-learning-agent.md) | The Learning agent: a Learning page shows how far through each study plan the owner is, ticks a step after a passkey, and quizzes the owner on one note with the local model only | Accepted |
| [0051](0051-voice.md) | Voice on the PC: push-to-talk with faster-whisper on the CPU puts the words in the message box to check before sending, Piper reads replies aloud on request; models only from `syrion voice setup` pinned by commit and SHA-256, no audio kept, never through the relay, both switchable in Settings; amended: the LJ voice and voice orb, and Hands-free with the wake word "Syrion" (sent after a pause; tools still need cards) | Accepted |
| [0052](0052-backup-and-restore.md) | Backups: a daily zip of a checked SQLite snapshot (no sessions, no secrets) in a folder chosen at the PC and limited to the owner, keeping 14; not encrypted by the owner's choice; restore only with Syrion stopped | Accepted |
| [0053](0053-syrion-persona-and-greeting.md) | Chat speaks as Syrion: the local model gets a system message (polite, willing, never pretending, the owner's local time) and the cloud card is unchanged; "Syrion" alone in Hands-free is answered aloud with a random greeting for the time of day | Accepted |
| [0054](0054-code-projects-search.md) | Chat search over code projects: a "Code projects" switch, off by default; the repositories project notes name, read offline from their last commit (overview, dependency files, docs, decision records, commit subjects), never source code or the working folder; migration 0016 keeps the index | Accepted |
| [0055](0055-syrion-doctor.md) | `syrion doctor`: one read-only command checks everything Syrion needs (Python, Git, data folder, database revision, audit chain, stop, backups, Ollama and its models, dashboard, voice) and prints the fix for each problem; `--json` for the installer; it is Phase 10's smoke test | Accepted |
| [0056](0056-open-apps.md) | Opening apps from Chat: "open VS Code" opens an app the owner listed at the PC with `syrion apps add` at once, with no card; only the owner's own message in a fixed form, never the phone or during an emergency stop, every open audited | Accepted |
| [0057](0057-apps-settings.md) | Macro settings: add apps, websites, documents and folders from the PC's dashboard with a passkey, remove without; "open YouTube" opens a listed website in the chosen browser (default, Chrome, Edge or Firefox); `.lnk` shortcuts pinned by hash | Accepted |
| [0058](0058-wake-word.md) | Wake by voice: with the owner's switch on (passkey to turn on), the runtime listens on the PC's microphone and "Syrion" opens Chat in its own Chrome or Edge window with Hands-free on, or wakes the open page; off by default, quiet during Hands-free and an emergency stop, nothing kept | Accepted |
| [0059](0059-remote-voice.md) | Voice on a paired phone: Talk, Read aloud and Hands-free with the phone's microphone and speaker and the PC's speech models, through the relay; recordings sent as G.711 mu-law in 22 KiB parts (read by table, no decoder), replies compressed to Opus or AAC on the PC; wake by voice stays PC-only | Accepted |
| [0060](0060-setup-and-start-at-sign-in.md) | `syrion setup`: a rerunnable wizard (Python and Git, restore or a new database, dashboard build, Ollama models, voice, backup folder, start at sign-in, passkey, then `syrion doctor`), `--yes` for the installer; start at sign-in as three shortcuts in the owner's profile (`syrion-background` with no window, the tray, Start > Syrion opening Chat); `syrion runtime quit` closes it cleanly | Accepted |
| [0061](0061-config-export-and-import.md) | `syrion config export\|import`: the settings chosen with `syrion` commands as a readable JSON file, with no secrets or data; import shows each change, asks, goes through the usual stores, and only adds and sets; passkey permissions (Chat search, brief, websites) are listed, not imported | Accepted |
| [0062](0062-syrion-update.md) | `syrion update`: a fast-forward from the branch on GitHub only (no changed files, no own commits), after a backup by hand; only the steps the changes need (`uv sync`, `npm ci`, dashboard build), with `syrion*.exe` renamed out of uv's way; a failed step prints the way back, and the next run finishes it | Accepted |
| [0063](0063-chat-auto-model.md) | Auto in Chat, the default: for each message the runtime picks the best local model that is installed, fits in memory now and holds the conversation (`qwen3:8b`, then the 4B, then `gemma3:4b`); never a cloud model, never a retry after a failure; each reply shows the model | Accepted |
