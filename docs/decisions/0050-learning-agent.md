# ADR-0050: The Learning agent, study progress and a quiz from the owner's own notes

**Status:** Accepted · **Date:** 2026-12-04 · **Builds on:** ADR-0042, ADR-0045, ADR-0047

## Context
The Career agent saves a weekly study plan to `02_Areas/Career/Study` (ADR-0042): topics as
headings with checkbox steps under each. Nothing shows how far through a plan the owner is, and
ticking a step means opening Obsidian. The roadmap's Learning agent should show that progress and
help revise from the owner's own notes, with nothing leaving the PC.

## Decision
1. **A Learning agent with three tools.** It may propose `learning.read_study` (R0, new),
   `obsidian.edit_note` (R1) and `obsidian.read_note` (R0), and nothing else (S-08).
2. **Study progress.** `learning.read_study` takes no parameters; its target is the study folder,
   which must already exist. After a PC approval it reads up to 20 notes directly in the folder,
   newest name first, skipping RESTRICTED and hidden ones. A step is a checkbox list line
   (`- [ ] …`); done is `[x]`; a step's topic is the nearest heading above it below the note's
   title. At most 60 steps a note. Counting is done here from the note, never by a model. The
   page gets each plan's title, steps and counts, never the rest of the note.
3. **Tick a step.** The page sends a note from the last load and a step's place in it, never a
   path of its own or the text to write. The agent builds an `obsidian.edit_note` card that turns
   that one line's `[ ]` into `[x]`, with lines above added only until the old text is unique
   (refused as `edit_ambiguous` otherwise) and a check that exactly one more step is done. The
   edit tool refuses it if the note changed since the load (`changed`), keeps a backup first and
   keeps the note's line endings. The last load is kept in memory until local midnight.
4. **Quiz me.** The owner names one note (or picks a loaded plan). The card is
   `obsidian.read_note` for that note, R0 like the Notes page's Open, so a phone could see it but
   it reads only one note the owner chose. Once read, only the local model (`gemma3:4b`, checked
   like project refresh, ADR-0045) reads the note without its frontmatter, capped at 8,000
   characters and fenced as data, and writes up to 5 questions with answers, as JSON to a schema.
   Repeats, empty items and text that looks like a key are dropped. The page gets the questions,
   never the note's text; nothing is written. When the model is missing, not running or answers
   with something unusable there is no quiz and the page says why (`model_missing`,
   `unavailable`, `quiz_failed` and the rest). The last quiz is kept until the runtime restarts.
5. **A Learning page, on the PC only.** A WebSocket (session and Origin checked, frames of at most
   1,024 characters) carries read, tick, quiz and cancel. The relay has no message for it.

## Consequences
- A study plan's progress is visible and kept in the note itself, so Obsidian and the phone see
  the same ticks.
- Only checkbox lines count; a plan written another way shows no steps, and the page says what a
  step looks like.
- A quiz is only as good as the local model; answers are hidden until the owner opens each.
- With more than 12 tabs the phone's bottom bar now wraps to two rows, so each tab keeps a 24px
  touch target.
