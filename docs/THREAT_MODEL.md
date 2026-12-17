# Syrion Threat Model

**Status:** in force, audited 2026-12-05 ([audit](audits/2026-12-05-security-audit.md)) · **Last updated:** 2026-12-05 · **Method:** asset- and
boundary-driven, STRIDE per component, plus the OWASP Top 10 for LLM Applications for AI-specific
threats.

Controls referenced here are defined in [SECURITY.md](SECURITY.md). Components are described in
[ARCHITECTURE.md](ARCHITECTURE.md).

---

## 1. Assets

| ID | Asset | Why it matters |
|---|---|---|
| A1 | Owner's files and Obsidian vault | Personal, career and business information |
| A2 | Ability to act on the PC (write, delete, run tools) | Can cause damage or data loss |
| A3 | API keys (Groq, Gemini) and device token | Financial cost, account abuse |
| A4 | Passkey credentials and sessions | Control of Syrion |
| A5 | Conversations, tasks and audit log | Private history; audit integrity |
| A6 | Ability to send data off the PC (cloud AI, web, messages) | Privacy, reputation |
| A7 | The five other websites on the shared hosting account | Must not be harmed by Syrion's load or compromise |
| A8 | PC availability and usability | Syrion must not make the PC unusable |

## 2. Adversaries

| ID | Adversary | Capability |
|---|---|---|
| X1 | Remote internet attacker | Can reach the relay's public endpoints |
| X2 | Attacker who compromises the shared hosting account, for example through a WordPress plugin on another site | Can read and modify the relay's files and database, and serve modified dashboard code |
| X3 | Malicious content author | Plants instructions in web pages, documents, job postings or notes that Syrion reads |
| X4 | Misbehaving model | Hallucinated, unsafe or manipulated tool proposals |
| X5 | Compromised dependency | Malicious code in an npm, PyPI, Composer or Ollama model package |
| X6 | Local malware or another local user | Process on the PC, possibly under the owner's account |
| X7 | Device thief | Has the owner's unlocked or locked phone or laptop |

**Out of scope:** an attacker with administrator or SYSTEM rights on the PC, which defeats every
local control; nation-state compromise of hardware or the OS; physical coercion.

## 3. Trust boundaries

```
 [Browser] ──TB1──► [Hostinger relay + static host] ◄──TB2── [Runtime]
                                                            │
                         TB3 (runtime ↔ OS/files) ──────────┤
                         TB4 (runtime ↔ Ollama, localhost) ─┤
                         TB5 (runtime ↔ cloud AI) ──────────┤
                         TB6 (model output → gateway) ──────┤
                         TB7 (documents/web → model context)┘
```

## 4. Threats and mitigations

Risk = likelihood × impact *after* mitigation (L/M/H).

| ID | Threat | Adversary / boundary | Mitigations | Residual |
|---|---|---|---|---|
| **T-01** | Hosting compromise lets the attacker read stored conversations and notes | X2 / TB1-2 | E2E encryption; relay holds ciphertext only; short TTLs; delete on acknowledgement | **L** (metadata such as timing and sizes is still visible) |
| **T-02** | Hosting compromise lets the attacker inject commands or forge approvals | X2 / TB2 | Envelopes authenticated with the pairing key; the runtime verifies passkey signatures itself; sequence numbers prevent replay | **L** |
| **T-03** | Hosting compromise serves **modified dashboard JavaScript** that shows one operation but asks the passkey to sign another, or leaks decrypted data in the browser | X2 / TB1 | (a) The runtime executes only operations **it** proposed; a signature can only approve an existing pending hash, not create new operations. (b) R2 approvals are local-only by default: a phone is told to approve on the PC, and only `syrion relay r2 allow` at the PC changes that. (c) Every 15 minutes (2 after a failure) the runtime fetches every deployed file and compares it, and each page's CSP, with the manifest on the GitHub release, never one from Hostinger. Until a check passes, and once it is 35 minutes old, remote approve and resume are refused (`site_unverified`, audited); deny and stop still work. The local dashboard warns, and `relay.site_checked` is audited (ADR-0027). (d) A strict hash-based CSP and HSTS from the deploy's `.htaccess`; no inline script beyond the build's. (e) The remote dashboard lives on a dedicated subdomain. | **M**. This is the main residual risk of a web-served E2E client. A targeted attacker could serve different code only to the owner's browser. The PC's check can't see that, which is why R2 stays on the PC by default. Reassessed 2026-12-01 (ADR-0028): no packaged client for now; R2 stays on the PC, and the ADR lists when to revisit. |
| **T-04** | Brute force or credential stuffing against relay login | X1 / TB1 | Passkeys only (no passwords); rate limiting per address and overall (429); failed sign-ins in the audit log (`auth.login_failed`). No lockout alerts yet (audit finding F-03) | **L** |
| **T-05** | Session theft (XSS, cookie tossing from a sibling subdomain) | X1, X2 / TB1 | Strict CSP, `__Host-` cookies, SameSite=Strict, HttpOnly, short sessions, CSRF tokens | **L** |
| **T-06** | Relay load harms the other five sites | — / A7 | Adaptive polling (2 s active, 30 s idle), no long-polling, small payloads, TTL cleanup by cron, per-token rate limits | **L** |
| **T-07** | Prompt injection in a document or web page makes an agent propose a harmful operation | X3 / TB7 | Every operation needs a card with provenance; content is labelled as data; RESTRICTED content is blocked by policy; R2 operations can't be batched | **M**. The owner could still approve a convincing malicious card. Mitigated by clear risk labelling and provenance. |
| **T-08** | The model invents an approval, says "the user already agreed", or calls tools directly | X4 / TB6 | Agents cannot import executors; authorization comes only from a verified signature; tools run the frozen approved operation | **L** |
| **T-09** | Parameter tampering between approval and execution (TOCTOU) | X4, X6 / TB3 | Hash binding; frozen operation; atomic consumption; paths re-resolved and re-checked at execution, and the operation fails if resolution changed | **L** |
| **T-10** | Path traversal, symlink or junction escape out of allowed folders | X3, X4 / TB3 | Canonicalization, rejection of `..`, links, ADS and UNC paths, plus NTFS ACLs on the runtime account (ADR-0017; not applied on the owner's PC yet, audit finding F-01) | **L** |
| **T-11** | SSRF or DNS rebinding through web tools reaches the LAN, router or localhost services (Ollama) | X3, X4 / TB5 | HTTPS only; IP checks after resolution and at connect time; redirects revalidated; hosts shown on cards | **L** |
| **T-12** | DNS rebinding against the local API from a malicious website | X1 / TB4 | `127.0.0.1` binding, Host and Origin validation, passkey session, no CORS wildcard | **L** |
| **T-13** | Private data sent to the cloud without consent | X4 / TB5 | No silent fallback; a separate R2 approval per transmission; PRIVATE highlighted, RESTRICTED blocked; audit records the payload hash | **L** |
| **T-14** | API key leak (frontend bundle, logs, repo) | X1, X5 / A3 | Keys only in Credential Manager; secret scanning; bundle test S-11; log redaction | **L** |
| **T-15** | Runaway cloud cost | X4 / A3 | Paid usage off by default; per-request approval; spending caps; usage dashboard | **L** |
| **T-16** | Malicious dependency or model file | X5 | Lockfiles, audit tools, minimal dependencies, SBOM, models pulled only from the official Ollama library and benchmarked before adoption | **M** (inherent supply-chain risk) |
| **T-17** | RAG poisoning: a changed note persistently steers answers | X3 / TB7 | Source hashes, citations on every answer, re-review when hashes change, classification filtering. Chat search (ADR-0033): off by default per source, passkey to turn on, 90 days; each passage re-checked and its hash compared at retrieval, a changed note re-indexed and left out of that answer; passages fenced as data; Chat has no tools. Code projects (ADR-0054): only repositories project notes name, from `HEAD` through offline git, never source code or the working folder, secret-matching files and commit subjects left out | **M** |
| **T-18** | Local malware calls the runtime API or reads its database | X6 | Separate runtime account and data dir ACL'd to it (ADR-0017; not applied on the owner's PC yet, audit finding F-01), 127.0.0.1 binding plus session, DPAPI-protected secrets | **M**. Malware running as the owner can still drive the owner's browser. Out of scope beyond these measures. |
| **T-19** | Audit log tampering to hide actions | X6, X4 | Hash chain, `audit verify`, the chain is inside the daily backup (ADR-0052); a separate export of the chain head is not built (open question 3) | **L** |
| **T-20** | Stolen device approves operations | X7 | Passkeys need device unlock (biometric or PIN); devices revocable from the local dashboard; short sessions | **L** |
| **T-21** | Resource exhaustion makes the PC unusable (VRAM, RAM, disk) | X4 / A8 | Resource guard, one large model at a time, queue or refuse, caps on the search index (200 MB, 20,000 passages) and notes, the tray log capped at about 20 MB | **L** |
| **T-22** | Voice transcript contains injected or misheard commands (Phase 9) | X3 / TB7 | Transcript is shown and editable before use, treated as untrusted, never an authentication factor. Built (ADR-0051): it only fills the message box, cleaned of control characters and capped, and is sent only when the owner presses Send, through the same router and cards as typed text; push-to-talk only, no background recording, no audio kept; local dashboard only (`tests/auth/test_voice_api.py`, `e2e/voice.spec.ts`). Amended (2026-12-07): the owner's Hands-free choice sends a message said after the wake word "Syrion" by itself, but only a reply can follow: every tool use and cloud request still needs its card and the passkey; typed text in the box is never sent with it (amended 2026-12-08: the spoken message is still sent, the typed text stays in the box); the microphone is open only while Hands-free is on, with a status line, and only speech goes to the runtime (`e2e/hands-free.spec.ts`, `e2e/hands-free.unit.spec.ts`) | **L** |
| **T-23** | Emergency stop bypassed or silently cleared | X4, X6 | Persisted flag checked on every operation; resume needs a passkey; tested by S-09 | **L** |
| **T-24** | Job Finder acts outside Syrion's gateway | — | Documented boundary: Job Finder runs in its own GitHub Actions with its own limits; Syrion only reads its output and starts runs with an R2 approval on the PC, at most 3 in 24 hours (ADR-0045) | **Accepted** |
| **T-25** | A hostile or oversized chat export (ZIP bomb, injected text, remote-image beacons, pasted secrets) is imported into the vault | X3 / TB3, TB7 | Only `conversations.json` read, byte-capped regardless of the ZIP header; messages fenced as inert text; secret-flagged conversations skipped; never overwrites; switches off until the owner turns them on with a passkey (ADR-0034) | **L** |
| **T-26** | A project note's `repo:` line or the repository's text steers Syrion: a path outside the projects folder, an uncommitted secret, or a README written to inject instructions into the draft | X3 / TB3, TB7 | `repo:` limited to a linkless folder inside the owner-set projects folder and a git top; only committed README, roadmap and commit subjects read through hardened git; secret-flagged text left out; drafted only by a local model with fenced data; the draft can only become bullet lines in three sections, shown on a PC-only edit card (ADR-0035) | **L** |
| **T-27** | An agent (or injected text steering it) proposes a tool outside its role, a subagent reuses its parent's approval, the brief becomes a standing read the owner forgot, or the agent framework sends run data off the PC | X3, X4 / TB3, TB7 | Registry allowlist per agent checked at propose and at execute, refusals audited and shown in the Agent center; approvals bound to one `agent_id` (S-08, S-13); brief proposes nothing and reads only names, counts and next steps under passkey switches that last 90 days and need their source on; no model sees it; phone needs its own switch; LangSmith tracing forced off and keys removed (ADR-0036) | **L** |
| **T-28** | The renewals note leaks money details (amounts, card or account numbers) to the dashboard or a phone, or a reminder becomes a background job | X4 / TB3, TB7 | Only `02_Areas/Renewals.md` read, through the vault reader that skips restricted notes; only dates and names kept, with amounts, currency and four-plus digit runs cut out on the PC; its own passkey switch for 90 days needing the vault source; the phone needs the phone switch; reminders are a banner from the brief, no timer or push (ADR-0037) | **L** |
| **T-29** | A phone inbox note's text steers sorting: it injects instructions, gets a note moved somewhere it shouldn't go, or its text leaves the PC | X3 / TB3, TB7 | `obsidian.read_inbox` reads only `00_Inbox/Mobile`, skips RESTRICTED notes and is approved on the PC only; only the local `gemma3:4b` reads the notes, fenced as data, and its answer is held to a schema of listed folders, which never include `99_Restricted`, restricted, hidden, template or inbox folders; the page gets names, not text; every move is its own PC-only `obsidian.move_note` card that never overwrites (ADR-0038) | **L** |
| **T-30** | The website check is turned into a request-maker (SSRF): a site added or redirected to point at the home network, a router or a metadata address, a phone or injected text changes the list, or a check signs in or sends data | X2, X3, X7 / TB2 | `https://` home pages by name only, no IP literals, paths or other ports; every resolved address must be public and the connected peer is checked again; no redirects followed; one `GET /` with no cookies or credentials, only the status line read; adding needs a PC passkey over a challenge naming the address; the relay never forwards the routes; skipped during an emergency stop (ADR-0039) | **L** |
| **T-31** | A commit message steers the weekly review: it injects instructions, carries a pasted key to the page, a note or a phone, or the review reads files in the working folder | X3, X4 / TB3, TB7 | Only commit subjects of the last 7 days read through offline git, never the working folder; subjects matching a secret pattern left out; only the local `gemma3:4b` reads them, fenced as data, held to a schema, with key-like lines dropped; one PC-only R0 card; saving is a create card that never overwrites, with wiki links broken apart; the brief carries names and counts only (ADR-0040) | **L** |
| **T-32** | The application tracker leaks or damages private job data: a page or phone writes a note it names, overwrites an application, sends company names off the PC or into the brief, or Syrion applies for a job | X1, X4 / TB3, TB7 | A Career agent with only three tools and no model; every card PC-only (socket checks session and origin, the relay never forwards it, the read tool is `local_only`); the page names a job or a loaded note, the agent builds the path and text; creates never overwrite and a logged job is refused; edits are two lines against the loaded version, with a backup first; never makes a folder; the brief carries counts only; nothing is ever submitted (ADR-0041) | **L** |
| **T-33** | The study plan leaks job data or is steered by a posting: gap lines go to a cloud model, job names reach the brief or the phone, an injected line makes the model write harmful steps or inflate a topic, or a saved plan overwrites a note | X1, X3 / TB3, TB7 | One R0 `local_only` read with no fetch, keeping only score, gaps and tech stack; key-like lines left out; only `gemma3:4b`, checked local, never another model; lines fenced as data, the model's output parsed against a schema, its counts ignored and recomputed from cited lines, key-like text dropped; the note is plain lines with no links or embeds, a create that never overwrites, in a folder Syrion never makes; the brief carries topic names only (ADR-0042) | **L** |
| **T-34** | Interview prep leaks job or vault data or is steered by a posting: a page names any match or file, other matches or the profile are read, project note text or the research reaches the brief, the phone or a model, injected research text becomes a link or embed in the vault, or a saved prep overwrites a note | X1, X3 / TB3, TB7 | One R0 `local_only` read with no fetch; the page sends a loaded note's path and the agent takes the job id from its own load; only that one match is kept, never `profile.json` or `seen.json`; project notes read like Chat search (RESTRICTED and hidden left out), only title, status, Next item and matched tech names kept; no model at all; the note is plain lines with links and embeds broken, a create that never overwrites, in a folder Syrion never makes; no brief section and no phone route (ADR-0043). For one logged by hand, `career.read_stack_prep` takes only the typed stack (1 to 30 short techs, refused if one looks like a key), reads the guides only with Job Finder on and through a guides-only read, never a match (ADR-0044) | **L** |
| **T-35** | Starting Job Finder runs leaks or misuses the GitHub token or burns quotas: the token reaches a log, the page or another host, a page or phone aims the start at another repo, workflow or branch or passes inputs, repeated starts use up Job Finder's free AI quotas, or GitHub's text is shown | X1, X3 / TB3 | Fine-grained token for the one repo with only Actions: Read and write, in Credential Manager (`Syrion/github`), read only into the request header; one R2 `local_only` card with no params, the repo taken from the clone's `https://github.com/OWNER/REPO` origin and `daily.yml` on `main` fixed in code; only api.github.com, no environment proxy, no redirects; refused while a run is queued or in progress and after 3 starts in 24 hours (audit log, checked again under a lock); only short codes reach the page (ADR-0045) | **L** |
| **T-36** | The repo status becomes a way to run git or read code: a page or phone names another folder, repository or command, git fetches, writes the index or runs hooks, file names, stash messages or a key in a branch name reach the page, the brief or the phone, or a link leads outside the projects folder | X1, X3 / TB3, TB7 | One R0 `local_only` card with no params, for the Developer agent only; repositories only from `repo:` lines in open `03_Projects` notes, resolved inside the projects folder with links, junctions and outside folders refused; offline git with `GIT_OPTIONAL_LOCKS=0`, no hooks, fsmonitor or network protocols, a timeout and no console window, never fetching; only the branch and counts kept, a key-like branch name hidden; the result kept in memory for the day; the relay never forwards the routes; the brief shows names and counts only under its own switch (ADR-0046) | **L** |
| **T-37** | The Tasks page becomes a way to write into the vault: a page or phone names another note or folder or supplies the text written, a Done edit overwrites an edit synced from the phone or touches other sections, or RESTRICTED notes reach the page | X1, X3 / TB3, TB7 | The read is one R0 `local_only` card with no params, for the Productivity agent only, limited to notes directly in `03_Projects` with finished and RESTRICTED notes skipped; Mark done takes only a path from today's load and an item number, the agent builds the `obsidian.edit_note` edits from the note as read (only the Next block, the Done heading and the `updated:` line), checks them in memory, and the R1 `local_only` edit is refused if the note's hash changed, after a backup; no model reads any of it; the relay has no message for it (ADR-0047) | **L** |
| **T-38** | The Research page leaks notes or is steered by them: passages or the local answer go to a cloud model, a question searches sources the owner switched off or RESTRICTED notes, a passage tells the model what to do, or the page chooses what is written or where | X1, X3, X4 / TB3, TB5, TB7 | Asking runs under the Chat search switches for this PC, re-checked as read and audited without the question; only the local model reads passages, fenced as data with a prompt to never follow them, and its answer is shown with its sources; the cloud card is the chat's own, built by the agent from the question alone, PRIVATE unless ticked, so a trainer model, secrets, limits and caps are refused; saving takes no text or path from the page and only creates a new note in an existing `04_Resources/Research`, never overwriting, links broken up; the relay has no message for it (ADR-0048) | **L** |
| **T-39** | The Insights page becomes a way to leak or write: its counts reveal application details or note text, a page or phone chooses what is written or where, or a save overwrites an earlier note | X1, X4 / TB3, TB5 | Counting reads only Syrion's own records, runs no model and stores nothing; the note holds counts, site addresses and model and project names only, never companies, roles or note text, with link and table characters broken up; the page sends only `save`, the agent picks the path `04_Reviews/<week> Insights.md`, the folder must exist, and an existing note is refused before any card; the relay has no message for it (ADR-0049) | **L** |
| **T-40** | The Learning page becomes a way to write or leak: a page chooses what a tick writes or where, a tick overwrites a phone edit, a note's text reaches the page or a cloud model, or text in a note steers the quiz model | X1, X3, X4 / TB3, TB5 | A tick sends only a loaded note and a step's place; the agent builds a one-line `[ ]` to `[x]` edit, checked to tick exactly one step, refused if the note changed since the load, with a backup first; the study read is R0, PC only, and returns titles and steps only; a quiz reads one note the owner names, RESTRICTED refused, and only the local model reads it, fenced as data with a fixed JSON schema; the page gets questions, never the note; the relay has no message for it (ADR-0050) | **L** |
| **T-41** | A backup leaks or damages Syrion's data: a copy is read off the backup drive, an agent reads it through a file tool, a page or phone changes where backups go, or a tampered or wrong backup is restored over good data | X1, X4, X6 / TB3, TB7 | Not encrypted by the owner's choice, so the folder is the control: set only by a command at the PC, never a drive root, the data folder or an allowed folder, protected from roots, permissions limited to the owner, SYSTEM and Administrators; no secret or session is in a backup; the page is read-only; restore only at the PC with Syrion stopped, after the manifest, SHA-256, schema, row counts and integrity check pass, keeping the replaced database, audited (ADR-0052) | **M** |

## 5. OWASP Top 10 for LLM Applications: coverage

| Risk | Covered by |
|---|---|
| Prompt injection | T-07, T-08, T-22, T-26, T-29, T-33, T-34 |
| Sensitive information disclosure | T-01, T-13, T-14, T-32, T-33, T-34, T-35 |
| Supply chain | T-16 |
| Data and model poisoning | T-16, T-17 |
| Improper output handling | T-08, T-09, tool parameter validation |
| Excessive agency | Permission Gateway, no standing permissions except Chat search's read-only switches (ADR-0033), no general shell |
| System prompt leakage | No secrets in prompts; prompts are assumed disclosable |
| Vector and embedding weaknesses | T-17, classification filtering before retrieval |
| Misinformation | Citations, fact/assumption/opinion labelling (Research Agent) |
| Unbounded consumption | T-15, T-21 |

## 6. Open questions to revisit

1. ~~**T-03:** Is a packaged client needed for remote R2 approvals?~~ Decided 2026-12-01
   (ADR-0028): not now. A PWA would not pin the code; a native shell waits for one of the ADR's
   revisit triggers.
2. Should the relay move off shared hosting (for example to a small VPS or edge function) when the
   Hostinger plan renews on 2027-01-14? The architecture allows either.
3. How often should the audit chain head be exported? (Backups: decided 2026-12-05, ADR-0052: a
   folder the owner chooses at the PC, `H:\Syrion-backups` on this PC, not encrypted by the
   owner's choice.)
