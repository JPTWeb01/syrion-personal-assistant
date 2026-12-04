# ADR-0040: The weekly project review, from git history on the PC

**Status:** Accepted · **Date:** 2026-12-03 · **Builds on:** ADR-0029, ADR-0035, ADR-0036, ADR-0038

## Context
The roadmap asked Syrion to look back once a week at each project: what changed, and what comes
next. The facts are already on the PC: each project note in `03_Projects` says what is next, and
a note with a `repo:` line (ADR-0035) names a git repository in the projects folder. Commit
messages are untrusted text (X3): anyone with access to a repository can write one, and a
subject can carry a pasted key. The working folder can hold files that were never meant to be
read, so the review must not touch it.

## Decision
1. **One card, on the PC.** The Notes page gets a Projects card with "Review this week". It
   proposes one R0 `projects.review` card for the projects folder, with the first day to look at
   (today and the 6 days before it) as its only parameter. The card is approved with a passkey
   on the PC only. It is refused if the projects folder isn't set (`no_projects`), the code
   source or the vault source is off (`code_off`, `source_off`), the projects folder changed
   (`repo_moved`) or the week moved on before approval (`stale_review`). The notes agent's
   allowlist gains `projects.review`.
2. **Only git history is read.** For each note directly in `03_Projects`, skipping notes marked
   done or archived, RESTRICTED notes and hidden folders (as the brief reads them), at most 20,
   it takes the note's title and the first open item under its Next heading. With a `repo:` line
   it reads the subjects of up to 50 commits from the last 7 days, from the repository's last
   commit, with the same offline git as `projects.read_repo`: no hooks, no shell, no network.
   Never the working folder, never a file. A subject that matches a secret pattern is left out
   and counted. A note without a `repo:` line, or whose repository can't be found, is listed with
   the reason.
3. **Only the local model summarises.** After the card runs, `gemma3:4b` reads each busy
   project's subjects, fenced as data, and writes 2 or 3 short lines, held to a JSON schema;
   lines that look like a key are dropped. A cloud model is never used. If the local model isn't
   running, isn't set up or answers with something unusable, the page shows the plain commit
   subjects and says why. A project with no commits says "Quiet this week".
4. **Kept for the week, saved only on request.** The review is kept in the runtime's memory
   until the ISO week changes. "Save as note" proposes an ordinary `obsidian.create_note` card
   for `04_Reviews/<week>.md`, like `2026-W49.md`, which never overwrites. If the vault has no
   `04_Reviews` folder the save is refused (`no_review_folder`) and the owner is told to create
   it in Obsidian. The note is plain text: wiki links and embeds are broken apart.
5. **In the brief, under its own switch.** A "Projects this week" switch in Settings, Morning
   brief (passkey, 90 days, needs the code source) adds a section with each reviewed project's
   name and commit count only, never the subjects or the summary. Like the Websites section it
   is read again on every open, so a review run since the morning shows at once. On a Monday
   before the week is reviewed, Home shows a reminder to review. The phone sees the section only
   while the phone switch is on.

## Consequences
- The owner gets a weekly look back with one passkey approval, without any file in a repository
  being read and without anything leaving the PC.
- The review covers only commit subjects; work that wasn't committed doesn't show.
- The review is lost when the runtime restarts, unless it was saved as a note. No migration.
- There is no timer: the Monday reminder is a line on Home, not a background job.
