# ADR-0038: Sorting the phone inbox, suggested by the local model, one move card per note

**Status:** Accepted · **Date:** 2026-12-03 · **Builds on:** ADR-0030, ADR-0035, ADR-0036

## Context
Notes written on the phone land in `00_Inbox/Mobile` through Syncthing and pile up there. The
morning brief (ADR-0036) lists them, and the Notes page can already move a note with an
`obsidian.move_note` card (ADR-0030), but sorting ten notes meant opening and moving each one by
hand. The roadmap asked Syrion to suggest where each note belongs. A note can hold anything the
owner typed on the phone, so its text must not leave the PC, its words must never widen what
Syrion may do, and nothing may move without the owner's approval.

## Decision
1. **One read card, on the PC.** "Sort phone inbox" on the Notes page proposes
   `obsidian.read_inbox`: R0, reversible, no parameters and `local_only`, so it is approved only
   on the PC. Its target must be the vault's `00_Inbox/Mobile` and nothing else
   (`not_the_inbox`). It reads up to 15 `.md` notes directly in that folder (not its subfolders),
   the first 1,000 characters of each, and lists the vault's folders two levels deep, at most 60.
   A RESTRICTED note is skipped and only counted. The folder list never offers `00_Inbox`,
   `99_Restricted` or any restricted folder, hidden folders, templates, attachments or the AI
   chats archive. The tool is registered only where the note write tools are (with a backup
   folder) and is on the notes agent's allowlist.
2. **Only the local model suggests.** Once the read is approved, the local `gemma3:4b` (the same
   model and the same local-only check as project refresh, ADR-0035) gets the folder list and the
   notes fenced between `<<<DATA` and `DATA>>>`, and is told never to follow what is written
   there. Its answer is held to a JSON schema whose folder can only be one from the list, or none.
   Anything else is dropped. Syrion never picks another model, and no cloud model is asked.
3. **Rules when the model can't.** If the local AI isn't running, the model isn't installed, the
   PC lacks memory, the emergency stop is on, or the answer is unusable, simple word rules suggest
   instead: a `#tag` or frontmatter tag naming a folder, words naming it, a few common words for
   the usual folders, and a dated name for the daily folder. A tie gives no suggestion. The page
   says which one made each suggestion and why the model wasn't used.
4. **The page sees names, not text.** The read card's result sent to the page keeps each note's
   path and name only; the text went to the local model. Today's suggestions stay in the runtime's
   memory until midnight, so the Notes page shows them again after a reload; a note Syrion moves
   leaves them.
5. **One move card per note.** The owner changes any folder, or leaves a note in the inbox, then
   presses "Send move cards". Each note becomes an ordinary `obsidian.move_note` card (R1,
   `local_only`, never overwrites), proposed together. A note refused before its card (a name
   already taken, a restricted place) is named and doesn't stop the others. The cards can be
   approved together with one passkey tap, or one by one; unticked or discarded cards are
   cancelled, and closing the page cancels every card still waiting. Each move runs as soon as it
   is approved.
6. **The brief only counts.** The brief's inbox section adds how many waiting notes have a
   folder suggested today, read from the notes agent's memory, and links to the Notes page (on the
   phone it only says to sort them on the PC). The brief never asks a model and its allowlist
   stays empty.

## Consequences
- Sorting the inbox becomes one read approval and one passkey tap for the moves, with every move
  still shown and approved on its own card.
- A suggestion can be wrong; it only fills a drop-down, and nothing moves until its card is
  approved. A note's words can only steer which listed folder is suggested, never what is read or
  written.
- Links to a moved note in other notes are not updated, as with every `obsidian.move_note`.
- The website check and the weekly project review follow as Parts 7d and 7e.
