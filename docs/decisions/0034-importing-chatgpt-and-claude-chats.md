# ADR-0034: Importing ChatGPT and Claude chats into the vault archive

**Status:** Accepted · **Date:** 2026-12-02

## Context
ADR-0029 planned Part 6c: the owner's past conversations with ChatGPT and Claude become notes in
`05_Archive\AI Chats`, so Syrion can read and search them like the rest of the vault, behind
their own switches that start off. Both services export a ZIP whose `conversations.json` holds
every conversation. That file is large, written by other parties' software and full of text
nobody reviewed: pasted secrets, links, Markdown that Obsidian would render, and possibly text
written to steer an assistant (X3).

## Decision
1. **At the PC only, from the CLI.** `syrion import chats PATH [--dry-run]` reads a ChatGPT or
   Claude export (the ZIP or its `conversations.json`). There is no dashboard or phone import and
   no new API: the owner downloads the export and runs one command. `--dry-run` writes nothing
   and lists the first notes it would create.
2. **Only `conversations.json` is read, from inside the ZIP, without extracting.** The member's
   size is capped at 512 MiB and at most cap + 1 bytes are read whatever the ZIP header claims,
   so a ZIP bomb or a lying header stops at the cap. At most 50,000 conversations, 200,000
   characters a message. Images, files and attachments are never read: the note says
   "[an image or file, left out]". The provider is detected from the shape of the file.
3. **Only what was said.** ChatGPT's branching tree is followed from the current message back to
   the start, so edited-away branches and hidden system or tool messages are left out. Only the
   owner's and the assistant's text is kept.
4. **One note per conversation, never overwriting.** `05_Archive\AI Chats\ChatGPT` or `…\Claude`,
   named `YYYY-MM-DD Title (id8).md`. A conversation whose eight-character id is already in the
   folder is skipped, so importing a newer export adds only new conversations; an existing name is
   never replaced (exclusive create, the same link checks as note writes). A long conversation is
   split into `part 2`, `part 3`… under 900 KiB each, inside the note tools' 1 MiB read limit.
   The folder is refused if it would be hidden or RESTRICTED, or outside the path policy.
5. **Inert text.** Each message sits in a fenced `~~~text` block longer than any run of tildes it
   contains, so Obsidian shows it as plain text: no remote images load (no tracking beacons), no
   embeds, links, headings or frontmatter take effect. Text is cleaned like every untrusted field
   (control and invisible characters removed). Notes are marked `classification: private`.
6. **Secrets stay out.** A conversation in which the secret scan finds anything is not written at
   all; the owner sees how many were skipped. Removing just the secret could leave the rest
   misleading, and those conversations are better redacted at the source.
7. **Switches off by default.** The `chatgpt` and `claude` sources start off. While one is off,
   its archive folder is invisible to the note tools (search, read, list, and an approved read
   that runs after the switch went off), to the Chat search index and to retrieval, which
   re-reads every hit. Turning one on needs a passkey like every source; the CLI's
   `syrion sources on chatgpt` works at the PC. No migration: the switches live in
   `runtime_meta`, and no row means the source's default.
8. **Audited by counts.** `chats.imported` records the provider and the numbers read, written,
   already there, skipped for secrets, empty and unreadable. Never titles, names or text.

## Consequences
- The owner's AI history becomes searchable without leaving the PC, and nothing of it reaches a
  model until the owner turns a switch on, and then only as PRIVATE data (never Gemini free).
- A conversation with a secret is missing from the archive until the owner removes the secret in
  the export or copies the useful parts by hand.
- Fenced notes are less pretty than rendered Markdown; that is the price of inert text.
- A changed export format makes the importer report the conversations as unreadable rather than
  guess; it has to be updated by hand.

## Alternatives
- **Render messages as Markdown:** readable, but runs untrusted Markdown in Obsidian (remote
  images, embeds). Rejected.
- **Redact secrets and import the rest:** keeps more history, but a partly scrubbed conversation
  can mislead and a missed variant would land in the vault. Rejected for now.
- **Import from the dashboard:** needs a file upload path into the runtime from a browser that
  might be the phone. Rejected; the CLI at the PC is enough for an occasional job.

## Amendment (2026-12-07): Claude's projects and memories
Claude's export now comes as a list of separate ZIPs. `conversations-000.zip` still holds
`conversations.json` and imports as before. Two more are read by the same command:

1. **`projects-000.zip`**: each `projects/*.json` becomes one note in
   `05_Archive\AI Chats\Claude\Projects`, named `YYYY-MM-DD Name (id8).md`, with the project's
   description, instructions and documents, each in its own fenced `~~~text` block under a
   `## Description`, `## Instructions` or `## Document: name` heading. The creator's name is not
   kept. Claude's own example project (`is_starter_project`) is left out. A project with only a
   name still gets a short note, so the memory note can name it.
2. **`memories-000.zip`**: each `memories/*.json` becomes one note in `...\Claude\Memories`,
   named `YYYY-MM-DD Claude memory (hash8).md`, where the hash is of the note's text: an unchanged
   memory is skipped, a changed one adds a new note beside the old. Project memories and memory
   files under `/projects/<id>/` are labelled with the project's name, read from the notes already
   in `...\Claude\Projects` (so projects are imported first), or `project <id8>` otherwise.
3. **The same rules as chats.** Read inside the ZIP without extracting, 512 MiB in all whatever
   the headers say, at most 10,000 files, never overwriting, secret-scanned per note, fenced text,
   `classification: private`. Both folders are under `...\Claude`, so the `claude` source switch
   covers them. `chats.imported` gains `kind` (`conversations`, `projects` or `memories`) and
   `starter`, still counts only.
4. **Headings from the export can't form markup.** Titles and section headings taken from the
   export (conversation titles too, from now on) have `[`, `]`, `<` and `>` replaced with spaces,
   so no link, image, embed or HTML tag forms outside the fenced blocks.
