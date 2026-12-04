# ADR-0044: Interview prep for an interview logged by hand

**Status:** Accepted · **Date:** 2026-12-04 · **Builds on:** ADR-0041, ADR-0042, ADR-0043

## Context
Part 8b-3b. ADR-0043 gives "Prepare" only to an interview logged from a Job Finder match, because
only those have research. The owner also logs applications by hand, on the Applications page's
form, and gets interviews for them. For those there is no research, but the owner knows the job's
tech stack from the posting, and the matching projects and study topics are still worth having on
one page. A model is still not needed.

## Decision
1. **One more read card, R0, on the PC only.** The Career agent gets `career.read_stack_prep`
   (`local_only`). "Prepare" now also shows on an interview with no `job_id`. It opens a box,
   "Tech stack for this job"; the owner types techs separated by commas and presses "Find my
   matches". The page sends the loaded note's path and the typed list; the agent proposes the card
   with the list as its only params. Ones from Job Finder keep `career.read_prep` unchanged.
2. **The stack is checked twice.** 1 to 30 techs, each 2 to 60 characters on one line, kept once
   (case-insensitive), refused with `invalid_stack` otherwise or if an item looks like a key or a
   password. The tool refuses params that aren't exactly that cleaned list, or another target.
3. **It reads what ADR-0043 reads, minus the match.** The project notes in `03_Projects`, matched
   the same way (RESTRICTED, hidden and finished notes left out; title, status, Next item and
   matched tech names kept), and this week's study plan topics from memory. The study guides are
   read only when Job Finder is set and its source is on, through a reader call that lists and
   reads only the guides folder at the last fetched `origin/main`: no match, `profile.json` or
   `seen.json` is read and nothing is fetched. Otherwise the guides are left out and the page says
   why (`not_set`, `off`, `unavailable`).
4. **The page and the note say there is no research.** The prep card shows the typed stack, the
   projects and the study section, and a line that no company research is available. "Save as
   note" is the same create card for `02_Areas/Career/Interviews/<Company - Role>.md`, with no
   `job_id` in the frontmatter and empty "Questions they may ask", "Questions to ask them" and "My
   answers" sections to fill in. It never overwrites.
5. **Nothing else changes.** No model, no migration, no new dependency, no relay change, no brief
   section and nothing on the phone. The typed stack isn't saved back into the application note.

## Consequences
- Every interview can be prepared, not only ones found by Job Finder.
- The page is only as good as the stack the owner types; word matching can still miss a project
  that names a tech differently.
