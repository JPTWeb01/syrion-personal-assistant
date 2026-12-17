# ADR-0054: Chat search over code projects

**Status:** Accepted · **Date:** 2026-12-16 · **Builds on:** ADR-0029, ADR-0033, ADR-0035, ADR-0046

## Context
The owner asked to be able to ask Syrion about their own stack and projects: "what did I build
DevQuiz with?", "which of my projects use Flask?", "what did I do last on Syrion?". General
knowledge ("what is Flask?") already comes from the model. What it can't know is the owner's own
projects. Chat search (ADR-0033) searched the vault, past chats and Job Finder. Project notes
name their repositories with a `repo:` line (ADR-0035), and the note refresh and the Developer
agent (ADR-0046) read those repositories offline through git. Nothing let Chat search them.

A vector database was considered again and rejected: the existing index (SQLite FTS5 plus float32
embeddings scored with numpy, merged by reciprocal rank fusion) is fast enough to the
20,000-passage cap (benchmark 2026-12-06). Indexing source code was rejected too: it is noisy for
"what stack" questions, would fill the cap, and is where secrets hide.

## Decision
1. **A fourth indexed source, `code`.** A Chat search switch "Code projects", off by default,
   turned on with a passkey on the PC or `syrion search on code` at the PC, lasting 90 days, like
   the others. It also needs the `code` source (ADR-0029) and the vault on, and a projects folder
   set (`syrion projects set PATH`). Switching any of them off stops Chat from using these
   passages at once, and the index forgets them on its next pass.
2. **Which repositories.** Only those a project note directly in `03_Projects` names with a
   `repo:` line, resolved inside the projects folder exactly as the note refresh resolves them
   (no links or junctions, nothing outside, the repository's top only). RESTRICTED notes are
   skipped; finished projects are kept. At most 30 repositories.
3. **What is read, from `HEAD` only, through offline git** (`search/code.py`): an overview (name,
   note, last commit, files counted by language, where the dependency files are); dependency
   files up to three folders down, outside hidden, dependency and build folders, with
   `package.json`, `pyproject.toml`, `requirements*.txt` and `composer.json` summarised into
   their dependencies and versions; the Markdown files at the top and in `docs/`, and decision
   records in `docs/decisions`, `docs/adr` or `docs/adrs`; the last 30 commit subjects. At most
   150 documents a repository. Never the working folder (so `.env` and uncommitted files can't be
   seen), never source code, never the network. A file over 256 KiB, or any file or commit
   subject matching a secret pattern, is left out.
4. **Followed by commit.** The indexer reads a repository again only when its `HEAD` changed, and
   re-embeds only documents whose hash changed. Paths are `<repo>:<path>`, citations read
   "Code project › DevQuiz › README.md", and `chat.searched` records those paths, never text.
5. **The same handling as every passage.** Untrusted text (X3), cleaned and fenced as
   `<<<SOURCE n` data; PRIVATE, so a cloud request carrying them needs the transmission card and
   is never sent to Gemini.
6. **Migration 0016 keeps the index.** The `search_docs` CHECK constraint must allow `code`.
   Unlike 0013, the rows and their embeddings are copied aside and put back (FTS5 refilled by its
   trigger), so the owner doesn't wait for a full re-embed. Downgrading drops only the `code` rows.

## Consequences
- Chat can answer stack and project questions from the owner's own repositories, with sources.
- Answers reflect the last commit, not work in progress; this is deliberate.
- A project without a `repo:` line in its note is invisible to Chat search.
- The index holds more passages; a large ADR folder counts toward the 20,000 cap.
- Tests: `tests/search/test_code.py` and the 0016 test in `tests/test_migrations.py`.
