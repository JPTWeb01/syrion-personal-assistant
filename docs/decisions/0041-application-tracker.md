# ADR-0041: The application tracker, with the Career agent

**Status:** Accepted · **Date:** 2026-12-03 · **Builds on:** ADR-0029, ADR-0030, ADR-0031, ADR-0036, ADR-0040

## Context
Part 8b starts with tracking job applications. Job Finder already finds and scores jobs, but
nothing records which ones the owner applied to, or how each one is going. The owner keeps
everything else in the Obsidian vault, so the tracker belongs there too: one note per
application, which the owner can read and edit on the phone through Syncthing. Application data
is PRIVATE (companies, roles, dates). Syrion must never apply for a job or send anything.

## Decision
1. **A Career agent with three tools.** A new in-process agent, `career`, is added to the
   registry with only `career.read_applications`, `obsidian.create_note` and
   `obsidian.edit_note`. It never uses a model, local or cloud, and nothing it reads or writes
   leaves the PC. Every card it proposes is approved with a passkey on the PC only: the
   Applications page's socket (`/api/career/ws`) checks the session and the runtime's own
   origin, and the relay never forwards it. `career.read_applications` is `local_only`.
2. **One folder, never made by Syrion.** Notes live directly in
   `02_Areas/Career/Applications`. If the folder isn't there, every proposal is refused with
   `no_career_folder` and the page tells the owner how to create it in Obsidian.
3. **"I applied" proposes a note; it never overwrites.** On the PC's Jobs page each match card
   gets an "I applied" button. It proposes a create card for `Company - Role.md` (unsafe
   characters stripped) with frontmatter: company, role, `status: applied`, the applied and
   updated dates (today), the link (https only), location, score and the match's id, then an
   empty "## Notes" section. A note with that name already there is refused (`exists`), and a
   match whose id is in the last load is refused (`already_logged`). The Applications page has a
   form for jobs found elsewhere: company, role, link and the applied date (today or up to a year
   back). The page only names the job; the agent builds the path and the text itself.
4. **Reading is one R0 card.** It reads only the frontmatter of the notes directly in the folder
   (at most 200, newest first), skipping RESTRICTED notes. The page gets company, role, status,
   dates and link. The note's version and its exact status lines stay in the runtime's memory,
   so the page never sends a path to write or an edit.
5. **A status change is an edit card with a backup.** Applied, interview, offer, rejected or
   withdrawn. The agent builds a two-line edit (status and updated) against the loaded version.
   A backup is kept first, as for every note edit (ADR-0030), and the edit is refused if the
   note changed since the load. A note still at `applied` 14 days after its last update shows a
   "Follow up?" tag.
6. **In the brief, counts only.** An "Applications" switch in Settings, Morning brief (passkey,
   90 days, needs the vault source) adds a section with the total and the count at each status,
   and how many need a follow-up. It never names a company or a role, and it is read again on
   every open. The phone sees it only while the phone switch is on.

## Consequences
- The owner logs an application in two clicks and a passkey, and sees every application with
  its status in one list, on the PC.
- Changing a status from the phone isn't possible; the owner can still edit the note in
  Obsidian, and the next load picks it up.
- The loaded list lives in the runtime's memory and is lost on a restart; loading again is one
  card. No migration and no new dependency.
- While building this, `projects.review` (ADR-0040) was found not to be marked `local_only`
  even though the ADR says it is approved on the PC only. It is now.
