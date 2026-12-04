# ADR-0043: Interview prep from Job Finder's research and the project notes

**Status:** Accepted · **Date:** 2026-12-03 · **Builds on:** ADR-0031, ADR-0036, ADR-0041, ADR-0042

## Context
Part 8b-3. When an application reaches the interview stage, the owner wants one page with
everything worth reading before it. Job Finder has already researched each match: a company
summary, facts with sources, the tech stack, likely interview questions with talking points,
questions to ask them, and the gaps. The vault holds project notes in `03_Projects`, and Job
Finder writes study guides. The matches are PRIVATE and partly untrusted text (X3): postings and
Job Finder's own model output. A model is not needed: the research is already written, and
matching a tech stack to notes is a word search.

## Decision
1. **One read card, R0, on the PC only.** The Career agent gets one more tool,
   `career.read_prep` (`local_only`). A "Prepare" button shows on an application note at status
   `interview` that was logged from a Job Finder match (it has a `job_id`). The page sends only the
   loaded note's path; the agent takes the `job_id` from what it loaded and proposes the card,
   approved with a passkey on the PC. A note logged by hand is refused with `no_research`, and one
   not at interview with `not_interview`.
2. **It reads one match and nothing else of Job Finder's.** At the clone's last fetched
   `origin/main`, through the same reader the Jobs page uses: it never fetches, never touches the
   working folder and never reads `profile.json` or `seen.json`. It keeps that match's company,
   title, place, link, score, research, questions, questions to ask and gaps. A match no longer
   in the download is refused with `gone`. It needs the Job Finder source on and is refused if the
   folder moved since the card was made.
3. **Project notes and guides are matched by Syrion, not a model.** The notes directly in
   `03_Projects` (at most 50 read, the vault source on, RESTRICTED notes and hidden folders left
   out as for Chat search, finished ones skipped) that name a tech from the stack as a whole word
   are listed with the techs they name and their "Next" item, the top 5. Names of three letters or
   fewer must match their case ("Go", not "go"). The same matching picks the study guide sections
   that mention the stack, and this week's study plan topics that touch it (ADR-0042). No note
   text beyond the title, status and Next item is shown.
4. **Kept in memory.** The last prep is shown on the Applications page until the runtime
   restarts. No migration and no new dependency.
5. **Saving is an ordinary create card.** "Save as note" proposes `obsidian.create_note` for
   `02_Areas/Career/Interviews/<Company - Role>.md`: frontmatter, the company, tech stack, a
   checkbox per question with its talking points, questions to ask, gaps, projects, study, and an
   empty "My answers" heading. Each line is plain text: wiki links and embeds are broken up. It
   never overwrites (refused with `exists`) and a missing folder is refused with
   `no_interview_folder`; Syrion never makes folders.
6. **Nowhere else.** No brief section, nothing on the phone, nothing sent to any model.

## Consequences
- One passkey before an interview puts the research, the owner's matching projects and what to
  study on one page, and in a note to fill in.
- The prep is only as good as Job Finder's research; the page and the note say to check the facts.
- Word matching can miss a project that names a tech differently ("k8s"); it never invents one.
