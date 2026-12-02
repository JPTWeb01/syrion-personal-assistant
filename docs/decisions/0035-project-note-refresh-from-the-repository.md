# ADR-0035: Refreshing a project note from its repository

**Status:** Accepted · **Date:** 2026-12-02

## Context
ADR-0029 gave each software project one short note in `03_Projects` (status, Goal, Stack, Now,
Next, Decisions, Links) and left code repositories out of the index. ADR-0030 made note writes
possible (R1, exact text or pieces against the note's hash, approved on the PC only) and left
Part 6b-2 for later: bringing a project note up to date from what the repository says. A
repository is the owner's own work but still untrusted text for a model (X3): a README or a
commit message can contain anything, the working folder can hold uncommitted secrets (`.env`),
and a folder name in a note could try to point outside the projects folder.

## Decision
1. **A `repo:` line names the repository.** A project note names its folder in its frontmatter,
   `repo: DevQuiz` or `repo: Syrion-Ecosystem/Syrion-Personal-Assistant`, relative to one
   projects folder the owner sets at the PC with `syrion projects set PATH` (`show`, `clear`;
   audited as `projects.set` and `projects.cleared`). The folder must be a real directory and may
   not be or contain Syrion's data folder. A value is refused (`invalid_repo`) if it has `..`, a
   hidden name, a drive or `:`, a trailing dot or space, a reserved character or more than four
   levels. The resolved folder must be inside the projects folder, reached without links or
   junctions, and be the top of a git repository (`git rev-parse --show-toplevel`). The Notes page
   offers to add the line, suggested from the note's "Local folder:" line, as an ordinary edit
   card.
2. **Only committed files, read through git.** `projects.read_repo` (R0) reads, at `HEAD`, the
   README (`README.md`, `README`, `README.txt`), the roadmap (`ROADMAP.md` or `docs/ROADMAP.md`)
   and the last 20 commit subjects, with `git ls-tree`, `git cat-file` and `git log`. The working
   folder is never read, so an uncommitted `.env` or edit cannot reach a model. Git runs with every
   transport refused (no network), hooks and fsmonitor off and no filters or textconv. A file over
   256 KiB, or one the secret scan flags, is left out whole and the page says so; a commit subject
   with a secret is left out and counted. Text is cleaned like every untrusted field and capped
   (12,000 characters a document, 200 a subject).
3. **Its own switch.** The `code` source ("Code projects") starts on. While it is off the tool
   refuses to propose and refuses an approved read before it runs (`code_off`).
4. **Two cards per refresh.** "Refresh from repository" first proposes the read: the card names
   the repository and exactly what will be read. Once that card is approved and the read has run,
   the local model drafts and Syrion proposes the change as a normal `obsidian.edit_note` card,
   which, like every note write, is approved only on the PC with a passkey. Nothing is written
   without that second approval, and the edit is checked against the note's hash so a Syncthing
   change made meanwhile is never overwritten.
5. **A local model only.** The draft comes from `gemma3:4b` through the local router. Syrion
   checks the model is registered and local before sending anything (`no_draft_model`,
   `cloud_model`) and never falls back to another model or a cloud provider. The note and
   repository text are fenced between `<<<DATA` and `DATA>>>` with fence markers inside broken
   up, and introduced as data, not instructions.
6. **The model can only write bullets in three sections.** Its JSON answer (`stack`, `now`,
   `next`) is cleaned: strings only, one line each, at most 200 characters, leading Markdown marks
   removed, at most 8, 6 and 5 items. Each existing section is replaced whole, heading included;
   a missing one is added at the end; an empty list leaves a section alone. The frontmatter's
   `updated:` line gets today's date. Goal, Decisions, Links and everything else stay as they are,
   and the edit card shows every change in full.
7. **A project template.** New note → "Use project template" fills the frontmatter (`status`,
   `updated`, `repo`) and the Goal, Stack, Now, Next, Decisions and Links headings, so a refresh
   can fill a new project's note straight away.

## Consequences
- A project note can be brought up to date in two approvals, without the code ever leaving the PC
  or uncommitted work being read.
- A small local model writes uneven drafts. The owner reads and can deny the card, or edit the note
  by hand; a bad draft costs nothing.
- Projects outside the one projects folder can't be refreshed until they're moved or the folder
  changes.
- The read card is R0 and can be approved from a paired phone like other reads; what it reads
  only goes to the local model, and the write still needs the PC.

## Alternatives
- **Read the working folder:** fresher, but reads uncommitted secrets and half-done work. Rejected.
- **Absolute paths in the note:** simpler, but a synced note could point Syrion anywhere on disk.
  Rejected for a name inside one folder.
- **Let a cloud model draft:** better prose, but sends private code descriptions off the PC.
  Rejected; never a silent switch either.
- **One card that reads and writes:** fewer clicks, but the owner would approve a change before
  seeing it. Rejected.
