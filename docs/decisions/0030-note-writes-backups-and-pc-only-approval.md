# ADR-0030: Notes are created, edited and moved by approved exact text, backed up outside the vault, and approved only on the PC

**Status:** Accepted · **Date:** 2026-12-01

## Context
Part 6a (ADR-0029) made the vault readable. Part 6b lets Syrion change it: write a new note, edit a
project note, and sort a phone note out of `00_Inbox\Mobile`. The vault is synced to the phone by
Syncthing, so a note can change between the moment Syrion reads it and the moment it writes. A
note's text is data and must not create, approve or widen an operation (S-10). RESTRICTED content
is never read or written (S-14). The owner chose three things for 6b: backups in Syrion's data
folder kept 30 days, note writes approved on the PC only, and the project refresh from a
repository (6b-2) built later.

## Decision

### Three R1 tools, each reversible
- `obsidian.create_note`, params `{"text"}`: writes a new `.md` note. It never replaces anything:
  the file is created with `O_CREAT | O_EXCL`, and a name that already exists is refused (`exists`).
- `obsidian.edit_note`, params `{"sha256", "edits": [{"old", "new"}]}`: `sha256` is the hash of the
  note's bytes as they were read. Each `old` must appear exactly once in the note; all the pieces
  are applied at once and must not overlap. An empty `old` is allowed only alone, to fill an empty
  note. Line breaks in params are `\n`; the tool keeps the file's own BOM and `\r\n` endings.
- `obsidian.move_note`, params `{"to"}`: moves or renames a note inside the vault. It never
  overwrites (`os.rename` on Windows, `link` then `unlink` elsewhere), and links in other notes are
  not updated; the card says so.
- What is approved is exactly what is written: the new text, or the old and new pieces against one
  hash. The card shows them: the dashboard renders the text and each piece (removed and added) from
  the hashed params, as plain text.
- Text is at most 40,000 characters per create or piece set, at most 50 pieces per edit, and no
  `\r` or invisible characters (the gateway already refuses bidi and zero-width characters).

### Checks before and after approval
- At proposal and again just before writing: the path is inside the vault, not hidden, not in a
  RESTRICTED folder; the source is on; the note is not RESTRICTED by frontmatter or by a secret in
  its text; and the result would not be RESTRICTED either (a `classification: restricted` line or a
  secret written in is refused, since Syrion could then no longer read it back).
- An edit re-reads the note and refuses it with `changed` if its hash moved since it was read: a
  phone edit synced in between is never overwritten. The replacement is written to a temporary
  file next to the note, the hash is checked once more, and then `os.replace` swaps it in.
- Writes use the same checked handles as reads (ADR-0014): no symlinks, junctions or hard links on
  the way, and the final path must equal the requested one.

### Backups outside the vault, kept 30 days
- Before an edit replaces a note, its exact bytes go to `<data dir>\note-backups\<id>.md` with a
  sidecar `<id>.json` (vault-relative path, SHA-256, size, time). They are outside the vault, so
  they never sync to the phone or show up in a search. Backups older than 30 days are deleted when
  a new one is saved and when the runtime starts.
- `syrion notes backups` lists them and `syrion notes restore ID` puts one back, at the PC only,
  like `syrion vault set`. A restore checks the backup's hash, refuses a RESTRICTED target, backs up
  the version it replaces first, and is audited as `note.restored`.

### Approved on the PC only
`ToolSpec` gains `local_only`. The relay dispatcher refuses to approve a bundle that contains a
local-only operation (`local_only`), even when the owner allowed high-risk approvals from the phone
(ADR-0027). The phone can still see and deny such a card. A note change is small, but a phone that
is lost or borrowed while unlocked should not be able to rewrite the vault.

### The Notes page
The page gets a New note form, and Edit and Move or rename buttons on an open note. Edit turns the
textarea into line-based pieces: each changed run of lines, widened with neighbouring lines until it
is found once in the note, or the whole note as one piece when that is simpler. After an approved
edit the page shows the backup id and the restore command.

## Consequences
- Every change to the vault is a passkey-approved card on the PC, with the exact text shown, and an
  edit can be undone for 30 days.
- Deleting a note is not a tool. Moving it to `05_Archive` is the way to put it away.
- A move leaves links in other notes pointing at the old name.
- If Syncthing changes a note while its card waits, the edit fails safely and the owner opens it
  again.

## Not done here
- 6b-2: refreshing a project note from its repository (README, roadmap and the last 20 commit
  messages, read-only, behind an approval card), and filling a new project note from the template.
  Built in [ADR-0035](0035-project-note-refresh-from-the-repository.md).
- Agents other than the notes agent proposing writes (Phase 7).
