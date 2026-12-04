# ADR-0047: The Productivity agent's Tasks page, every project's Next list in one place

**Status:** Accepted · **Date:** 2026-12-04 · **Builds on:** ADR-0029, ADR-0036, ADR-0041

## Context
Each project has one note in `03_Projects` with a `## Next` list of numbered items (ADR-0029). The
brief shows only the first item of each (ADR-0036), so the rest are seen only by opening every note
in Obsidian, and ticking one off means editing the note by hand: delete the line, renumber the
rest, remember to change `updated:`. The roadmap's Productivity agent should gather these lists in
one place and let the owner mark an item done, without becoming a way to write anything else into
the vault.

## Decision
1. **A Productivity agent with two tools.** `productivity.read_tasks` is R0, reversible,
   `local_only` and takes no parameters; the agent may also propose `obsidian.edit_note` (R1,
   `local_only`, a backup first), and nothing else (S-08). The read checks at proposal and at run
   that the vault is set and on and that its `03_Projects` folder is the one the card named.
2. **What is read.** Up to 40 notes directly in `03_Projects`, skipping notes marked `done` or
   `archived` and RESTRICTED notes, and from each the title, status and the open items under the
   first heading named `Next`, `Next:`, `Next (…)` or `Next: …` (up to 30, each shown cleaned and
   cut to 300 characters). Ticked `[x]` items and empty `1.` placeholders are left out; the first
   valid `YYYY-MM-DD` in an item is its due day. No model reads any of it. The brief's top Next
   item now uses the same heading rule, so a heading like `## Next (Syrion Phase 8)` is no longer
   skipped there.
3. **Kept for the day, in memory.** The agent keeps each note's text and hash with the list until
   local midnight, so a Done card is built without reading again. The page gets the list without
   the text; it is shown again when the page is opened later that day.
4. **Mark done moves the item to a Done list.** The page sends only the note's path from the last
   load and the item's place in it, never text. The agent builds the edits: the item (with its
   indented lines) leaves the Next list, the rest are renumbered from the list's own first number
   (an emptied numbered list keeps the template's empty `1.`), and `- YYYY-MM-DD text` goes to the
   top of the note's `Done` heading, which is added right after the Next list at the same level if
   there is none. A frontmatter `updated:` line becomes today. Two Done headings are refused. The
   edits are checked by applying them in memory and reading the result again before the card is
   made, and the edit tool applies them only if the note's hash still matches, keeping its line
   endings and BOM.
5. **A Tasks page, on the PC only.** One Load tasks button proposes the read on a WebSocket
   (session and Origin checked, frames of at most 1024 characters), then shows the dated items
   soonest first (overdue and due today in red, within 7 days in amber) and each project's list
   with a Mark done button. After a Done card runs, the page gets the changed list. The relay has
   no message for either, so a phone can't read or change tasks; it sees the brief's top items.

## Consequences
- The owner sees and clears every project's next steps in one place, with each change approved by
  passkey, backed up and kept in the note itself, where Obsidian and Syncthing see it.
- An edit made on the phone after the load makes the Done card fail with nothing written; the owner
  loads again. Nothing is merged automatically.
- Items outside `03_Projects`, under other headings or in notes past the first 40 are not shown.
  Adding tasks, due-day reminders and recurring tasks are left for later.
