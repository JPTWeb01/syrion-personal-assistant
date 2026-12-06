# ADR-0033: Chat searches the owner's data under a standing permission per source

**Status:** Accepted, amended while building 6d-1 and in Phase 10 (below) · **Date:** 2026-12-02

## Context
The owner wants Chat to work like talking to someone who knows all their data: ask a question,
get an answer drawn from their notes, Job Finder and past conversations, with where it came from.

Today Chat knows only the conversation and one attachment (ADR-0032). Every vault read is an R0
operation with its own approval card and passkey (SECURITY §3.4, ADR-0029), which is right for
a single read but makes a searching assistant unusable: one question can touch a dozen notes.

Part 6d (ADR-0029) already planned a local index with citations. What it left open was how
searching gets approved. The owner chose **a standing permission per source** (option A) over an
approval per question (B) or a 30-minute window (C), on 2026-12-02.

This loosens "deny by default" for one kind of action, so it gets its own ADR. Threats in play:
T-17 (a changed note steers answers), X3 (untrusted text in notes and job postings), S-14
(RESTRICTED never read), T-21 (the index eats the PC's memory or disk), and a stolen or misused
phone session (T-03).

## Decision

### The standing permission
- Each source gets a second switch, **"Chat may search this"**, next to its on/off switch in
  Settings → Sources and in `syrion sources`. It is **off by default**, for every source.
- **Turning it on** needs a fresh passkey assertion on the PC, over a challenge naming the source
  and its current state, exactly like turning a source on (ADR-0029). Never from a phone. It is
  refused while an emergency stop is active or while the source itself is off.
- **It lasts 90 days**, then turns itself off and Chat says so; turning it on again takes the
  passkey again. Settings shows the date it ends.
- **Turning it off** is immediate, needs only a dashboard session (the phone included), and
  deletes that source's passages from the index under `secure_delete`. So does turning the source
  off.
- **What it allows, and nothing else:** the runtime searches that source's index and reads the
  matching passages, for the **local model**, to answer a message the owner sent. It never allows
  writing, moving, sending, running anything, or reaching a cloud model.
- **From the phone**, Chat searches only if a third switch, "Also when I ask from my phone", is on
  (off by default, turned on with the passkey on the PC). The answers and passages then travel to
  the phone end to end encrypted through the relay, as chat already does.
- Every search is audited: one event per answer with the sources searched, the notes cited (path
  and SHA-256) and the number of passages. Never the query or the passage text.

### The index
- New tables in `syrion.db` (migration 0012): `search_docs` (source, path, SHA-256, size, mtime,
  classification, indexed_at) and `search_chunks` (document, position, heading, text, embedding
  as float32 bytes), plus an FTS5 table over the chunk text for keyword search. All on the PC, in
  the data folder with its ACL (SECURITY §4).
- **What goes in (6d-1):** vault notes the `vault` source covers, and Syrion's own past chat
  conversations (already in the same database). **6d-2:** Job Finder's matches and guides, from
  the jobs read, under the `jobs` source's switch. **6c** imports join through the vault, under
  their own switches.
- **What never goes in:** RESTRICTED notes and folders (decided by the same checks as
  `obsidian.read_note`), hidden folders, files that aren't `.md`, code repositories (ADR-0029),
  Job Finder's `profile.json` and `seen.json`, anything outside a source that is on.
- Notes are split by heading into passages of about 1,500 characters with a little overlap; each
  passage keeps its note path and heading for the citation.
- **Embeddings come from a small local model in Ollama**: `nomic-embed-text` (274 MB, about 0.5 GB
  of VRAM) unless the owner picks another. Pulling it is the owner's step. Without it, search
  falls back to keywords only (FTS5), and Chat says so.
- **Refreshing:** a scan on start, then every 10 minutes while idle, reads each note's size and
  mtime, re-hashes the changed ones and re-embeds only those. Deleted notes leave the index. A
  "Rebuild the index" button and `syrion index rebuild` start over. The resource guard (ADR-0019)
  pauses indexing while a chat reply runs or memory is short, and the index is capped at 20,000
  passages and 200 MB, refusing to grow past either with a note in Settings.
- No new Python dependency: cosine similarity over a few thousand vectors is fast enough in plain
  Python, and FTS5 is built into SQLite. *(Changed in Phase 10: numpy, below.)*

### How Chat answers
- **Search first, then answer (no tool calling).** For each message, while "Search my data" is on
  in Chat (on by default when any source allows it), the runtime searches the index with the
  message, combining keyword and embedding ranks, and keeps the best passages that fit the model's
  context: about 2,500 tokens for the default 8k model, about 6,000 for gemma3:4b. This works
  with every local model, including ones that can't call tools, and the model never decides what
  to read.
- **Checked again before the model sees it.** For each passage the runtime re-checks the note
  through the same handles as `obsidian.read_note`: still in the vault, not hidden, not
  RESTRICTED by folder, frontmatter or content, and its SHA-256 still the one indexed. A changed
  note is re-indexed first; one that fails a check is dropped and leaves the index (S-14, T-17).
- **Fenced as data.** Passages are cleaned like attachments and fenced one by one between
  `<<<SOURCE n: path › heading` and `SOURCE n>>>`, after a sentence saying they are data, not
  instructions. The model is asked to cite them as [n] and to say when they don't answer the
  question rather than guess.
- **Shown with the answer.** Under each answer, Chat lists the sources it was given: note path,
  heading, the note's date, and the passage itself folded. "Open in Notes" opens the note through
  the Notes page's normal read approval. The list is stored with the answer (a `sources` column
  on `chat_messages`, assistant messages only, at most 100,000 characters).
- **Cloud models only through a card.** If the owner picks Groq for a message, the runtime still
  searches locally, then the approval card lists every passage that would leave the PC, marked
  PRIVATE; nothing is sent until approved. Gemini's free tier never gets passages
  (`private_to_trainer`). The standing permission itself never covers a cloud model.
- **Still no tools.** Chat proposes nothing, approves nothing and changes nothing. A passage that
  asks for an action gets, at worst, a misleading answer (S-10).

### Changed while building 6d-1
Where these differ from the text above, these hold.
- **Three switches in their own card**, Settings → Chat search, and `syrion search status | on
  NAME | off NAME | rebuild`: `vault` (Vault notes), `chats` (Past chats) and `phone` (Also from
  my phone). Job Finder gets its own in 6d-2. The `vault` switch can only be on while the vault
  source is.
- **Off is a PC route too.** The relay never forwards `/api/search`, so a phone can't change a
  switch either way. The phone's way to stop everything is the emergency stop, which also pauses
  indexing and refuses turning a switch on or rebuilding.
- **Off takes effect for the next message at once**; the index for it is deleted by the indexing
  pass that the switch-off starts (at once from `syrion search off`).
- **Embeddings run on the CPU** (`num_gpu: 0`), so they never take VRAM from the chat model.
  Search by meaning drops passages below a cosine similarity of 0.5. Indexing waits while a chat
  reply runs; it does not yet look at free memory.
- **The keyword index covers each passage's heading and text**, so a note's title finds it.
- **Searched passages get up to 35% of the model's context**, less what the message and its
  attachment take, and at most 8 passages.
- **The stored sources hold the citation only**: number, source, note path or chat, and the
  heading trail. Never the passage text, so deleting a note leaves no copy of it in the history.
  There is no "Open in Notes" link yet, and the note's date isn't shown.
- **Chats are indexed as question-and-answer pairs**; the conversation being continued is never
  cited to itself.
- **For a cloud model** the dashboard doesn't search at all when the provider's free tier trains
  on requests; for Groq the passages go on the card and the request is PRIVATE.

### Changed while building 6d-2
- **A fourth switch, `jobs` (Job Finder)**, in the same card and `syrion search on jobs`. It needs
  the `jobs` source on, like `vault` needs the vault source.
- **What goes in:** Job Finder's 300 best matches (title, company, place, score and its reason,
  why it fits, gaps, the company research and questions to ask), the newest report's lesson and
  the study guides: what the Jobs page shows, through the same reader. Not the cover letters, and
  never `profile.json` or `seen.json`.
- **Read from the last fetched commit, never fetched.** Indexing runs no `git fetch` and makes no
  network request; the commit moves when the owner reads Job Finder on the Jobs page (the approved
  `jobfinder.read`). A pass re-reads Job Finder only when that commit changed.
- **Checked at retrieval:** a Job Finder passage is used only while the source is on and the
  clone is still recorded. Citations read `Job Finder › title at company` and the audit event
  lists the items used (`match/<id>`, `lesson/<date>`, `guide/<project>`).
- **Migration 0013** remakes the index tables so `jobs` is allowed. The index is a cache: it is
  emptied and refilled by the next pass; the switches and the chat history are untouched.

### Changed in Phase 10 (performance)
- **Search by meaning uses numpy.** Measured at the 20,000-passage cap, scoring each passage in
  plain Python took 660–930 ms per question. The vectors are now read once into a matrix, kept in
  memory until the index changes, and scored with one matrix product: 31 ms per question, about
  200 ms for the first after a change. numpy was already installed with the voice packages; it is
  now a direct dependency. The ranking is unchanged (highest similarity first, a tie to the newer
  passage, the 50 best, none under 0.5), and a test compares it with the plain definition.
- **The cache never widens what is returned.** The passages found are read again from the
  database with the sources allowed for this question, so a source switched off is never cited.
- **Not changed yet:** each indexed note recounts the whole index for the caps, so a full rebuild
  slows as it grows (about 19 ms per note at the start, 86 ms near the cap; 57 s for 1,000 notes
  and 20,000 passages). It runs in the background and only on a rebuild, so it is left as it is.

### Parts
| Part | What |
|---|---|
| **6d-1** | The switches, the index over vault notes and past chats, search-then-answer in Chat with sources, the phone switch, migration 0012, S-10/S-14/T-17 tests |
| **6d-2** | Job Finder's matches and guides in the index under the `jobs` source |
| then **6c** | ChatGPT and Claude imports, indexed through the vault under their own switches |
| then **6b-2** | Project notes refreshed from their repositories |

## Consequences
- The owner asks in plain words and gets answers from their own data, with the notes named, and
  without a passkey for every question.
- The guard moves from "approve each read" to "approve which sources Chat may search, every 90
  days". A stolen PC dashboard session could ask Chat about notes in those sources; a stolen phone
  session could only if the phone switch is on. Both are limited to what the owner turned on, show
  up in the audit log, and can be turned off from either device at once.
- PRIVATE note text now also lives in the index inside `syrion.db`, under the same folder ACL as
  the chat history, and leaves it when a note, a source or a permission goes.
- A 4B model reads a handful of passages per answer, not the whole vault, so broad questions
  ("summarize everything about X") get partial answers; the sources list shows what it saw.
- Injection gets harder, not impossible: a poisoned note can still mislead an answer. Citations,
  hash checks and the lack of tools keep it to that.

## Alternatives considered
- **An approval per question (B):** safest, but each question waits for a passkey, which is what
  the owner wanted to avoid. It remains how other R0 reads work.
- **A 30-minute window (C):** fewer prompts than B, but every session starts with a passkey and the
  window's scope is harder to see than a per-source switch.
- **Letting the model call search and read tools:** more flexible, but small local models call
  tools unreliably, gemma3 can't at all, and the model would choose what to read. Search-first
  keeps the runtime in charge.
- **A vector database or `sqlite-vec`:** a new dependency and service for a few thousand passages;
  plain SQLite is enough at this size and can be revisited past the 20,000-passage cap.
- **Indexing in the dashboard or in the cloud:** the index holds PRIVATE text and must stay on the
  PC (master prompt).
