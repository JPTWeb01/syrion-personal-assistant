# ADR-0029: The Obsidian vault is the source of truth, read through a notes agent, with switches for each source

**Status:** Accepted · **Date:** 2026-12-01

## Context
Phase 6 connects the owner's Obsidian vault (`C:\Vault`: `00_Inbox` … `05_Archive`, `90_Templates`,
`91_Attachments`, `99_Restricted`, synced elsewhere by Syncthing). The owner wants three things from
it: to keep track of their projects and ask about them, to keep ChatGPT and Claude conversations
somewhere searchable, and an on/off switch for each source. They want it organized, secure and
light on tokens.

SECURITY §6 classifies vault content from folder rules, note frontmatter and secret patterns, most
restrictive wins, and RESTRICTED is never readable (S-14). Text inside a note must not create,
approve or widen an operation (S-10). Roots (ADR-0014) decide where file tools may read. No HTTP
route proposes or executes; agents call the gateway in-process (SECURITY §4). Nothing proposes a
read today, so Phase 5's last exit item, an approval from the phone, is still waiting.

## Decision

### Layout: one short note per project is the source of truth
```
C:\Vault
├── 00_Inbox\Mobile\        every note made on the phone, until it is sorted
├── 03_Projects\            one note per active project
├── 05_Archive\Projects\    paused or finished projects
├── 05_Archive\AI Chats\    imported conversations: ChatGPT\, Claude\
├── 90_Templates\Project.md the project note layout
└── 99_Restricted\          never readable
```
- A project note follows one template of about a screen: frontmatter `status` (active, paused,
  done) and `updated`, then Goal, Stack, Now, Next (3–5 steps), Decisions (one line each), Links.
  Syrion answers project questions from these notes first.
- Code repositories are not indexed (refreshing is in
  [ADR-0035](0035-project-note-refresh-from-the-repository.md)). When the owner asks to refresh a
  project note (6b/6d), Syrion
  reads only that repository's `README`, roadmap and the last 20 commit messages, each read
  approved. It never reads `.env*`, `private/`, `node_modules/`, build output, `.git/` internals or
  anything matching a secret pattern.
- Imported chats live in the archive and are left out of everyday project answers. When one holds
  something worth keeping, Syrion proposes adding it to the project note (6b, R1).
- Notes written on the phone land in `00_Inbox\Mobile` (Obsidian's default location for new notes
  on that device). They are ordinary PRIVATE vault notes; sorting one into a project is a move the
  owner does, or Syrion proposes in 6b (R1).
- Claude Code's own memory files are not a source. They seed the first project notes once, written
  by hand with the owner's review; after that the vault is the only source.

### The vault
- `syrion vault set PATH` (at the PC, like `roots`) records the vault in `runtime_meta`, adds it as
  a PRIVATE root if no root covers it, and adds `99_Restricted` as a RESTRICTED root when that
  folder exists. `syrion vault show` prints the vault, its restricted folders and the switches.
  Another folder is restricted with `syrion roots add PATH --restricted`. Each change is audited
  (`vault.set`). No HTTP route or tool changes the vault or its roots.
- Hidden from every note tool: any folder whose name starts with a dot (`.obsidian`, `.trash`,
  `.stfolder`, `.stversions`, `.git`) and the RESTRICTED roots.

### Classification of a note (most restrictive wins)
1. **Folder:** inside a RESTRICTED root, or any folder named `Restricted` or ending in
   `_Restricted` (case-insensitive) → RESTRICTED.
2. **Frontmatter:** `classification: restricted | private | public` in the leading block. It is
   read by a small line parser, never a YAML library; a malformed block counts as PRIVATE.
3. **Secret patterns:** `find_secret` from the cloud tools (private keys, API keys, tokens) →
   RESTRICTED.
4. Otherwise PRIVATE. PUBLIC applies only when the frontmatter says so.

Rules 2 and 3 need the text, so they run inside the executor after the approval is consumed. A
RESTRICTED result returns the refusal `restricted` and none of the note's content, title or
matching lines.

### Source switches
- Settings → **Sources** in the local dashboard has a switch for each source, within what the PC
  commands allow:

  | Switch | Part | Default |
  |---|---|---|
  | Vault notes (all but the archive) | 6a | on |
  | Groq, Gemini (cloud models) | 6a | on (still needs a key) |
  | ChatGPT chats, Claude chats (archive) | 6c | off |
  | Code projects (refresh reads) | 6d | on |

- **Off** takes effect at once and needs only a dashboard session, because it only takes authority
  away. Tools and search skip the source, it leaves the index, and a cloud model leaves the chat
  menu. A proposal is refused with `source_off`, and so is a card already approved when it is run.
  Nothing is deleted, and keys stay saved. Settings → Sources is on the PC's dashboard only; from a
  phone, the emergency stop is the off switch.
- **On** needs a fresh passkey assertion on the PC over a challenge naming the source and its
  current state, so an old assertion can't turn it on again. It is refused while an emergency stop
  is active.
- At the PC, `syrion sources [list]`, `syrion sources off NAME` and `syrion sources on NAME` do the
  same without a passkey, like `roots`: whoever runs commands at the PC already holds that
  authority.
- Each change is audited (`source.enabled` / `source.disabled`, with the source name and the
  actor). A switch never adds a folder or lifts a restriction; that stays with `vault` and `roots`
  at the PC. Switches are stored in `runtime_meta`, so no migration is needed.

### Tools (R0, through the gateway, checked at proposal and again before running)
- **`obsidian.read_note`:** target is one `.md` file inside the vault, in a source that is on. It
  is read through ADR-0014's checked handles, as UTF-8 text of at most 1 MiB, and returns the text,
  classification and SHA-256. No parameters.
- **`obsidian.search`:** target is the vault or a folder inside it, params `{"query": "…"}` (1–200
  characters, one line). It matches names and lines, case-insensitive plain text, no regex. It
  visits at most 5,000 notes, 1 MiB each and 64 MiB in all, and returns at most 50 results, each with the path,
  classification, line number and at most 3 lines of 200 characters. RESTRICTED notes and switched
  off sources are skipped without a trace. It says when a limit cut the search short.
- Links inside notes are never followed, and embedded files are never read.

### Who proposes: the notes agent
- A **notes agent** (`agent_id: notes`) runs in-process, like the chat. The dashboard's **Notes**
  page talks to it over a WebSocket at `/api/notes/ws`, which needs a session, is local only and
  uses the chat's same-origin checks. The page asks "search for X in folder Y" or "open note Z".
  The agent fills in the `OperationProposal`, with destination "this dashboard only", and submits
  it.
- The card is approved like any other, with a passkey on the PC or a paired phone (R0 is not
  local-only). The agent then executes and sends the result to the page that asked, and nowhere
  else. A denied, expired or stopped card sends nothing.
- A note's text never reaches a model in 6a, so a note cannot propose anything (S-10).

### Tokens
- Answers over notes (6d) use the local model by default, which costs nothing and stays on the PC.
  Only the few most relevant short passages go into the context, never whole folders. A cloud
  model is used only when the owner picks it for a message and approves the card, and PRIVATE
  content stays blocked from Gemini's free tier.

### The parts
| Part | Adds |
|---|---|
| **6a** | `vault set/show`, classification, `obsidian.search` and `obsidian.read_note`, the notes agent, the Notes page, Sources (vault, Groq, Gemini), S-10/S-14 tests on vault content; closes Phase 5 |
| **6b** | Create and edit notes (R1: full content or diff, backup, a hash check against Syncthing changes), the project template, refreshing a project note from its repository |
| **6c** | `syrion import chats ZIP` for ChatGPT and Claude exports into `05_Archive\AI Chats`, one note per conversation, never overwriting, secret-scanned, audited by count; the chat switches ([ADR-0034](0034-importing-chatgpt-and-claude-chats.md)) |
| **6d** | Local index and embeddings over sources that are on, answers with citations, local model first; the code projects switch |

## Alternatives
- **Reuse `files.read` / `files.list` with the vault as a root:** no frontmatter or secret
  classification, no search, and `.obsidian` would show in listings. Rejected.
- **HTTP routes that propose:** these break SECURITY §4. Rejected.
- **Notes through chat commands:** this mixes card types into a stream that handles only cloud
  cards; chat with tools is Phase 7. Rejected for now.
- **Index the code repositories:** noisy, large, and close to secrets. Rejected.
- **Connect Claude Code's memory or a live ChatGPT/Claude account:** a second source drifts from
  the vault, and no supported API reads chat history. A live account would mean storing a login
  and breaking the terms of use. Rejected; exports are imported instead.
- **One approval for a session of reads:** faster, but SECURITY §2 needs one per tool call.
  Revisit after use.

## Consequences
- Each search and each note opened needs an approval: safe, and slow by design.
- The phone can approve its first real card, which closes Phase 5.
- Switches change what Syrion may use, not what it may reach; the PC commands remain the boundary.
- `obsidian.*` appears in the audit log with the note's path as the target, as `files.read` does.
