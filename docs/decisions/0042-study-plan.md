# ADR-0042: A weekly study plan from Job Finder's gaps, by the local model

**Status:** Accepted · **Date:** 2026-12-03 · **Builds on:** ADR-0031, ADR-0032, ADR-0035, ADR-0036, ADR-0040, ADR-0041

## Context
Part 8b-2. Each Job Finder match lists its "gaps", the skills the posting asks for that the
owner's profile lacks. Over a week those lines repeat (Kubernetes, GraphQL, a cloud). The owner
wants them turned into a short plan: a few topics to study this week, with small steps. The
matches are PRIVATE and partly untrusted text (X3): job postings, and Job Finder's own model
output. Only a local model may read them, as for the project refresh (ADR-0035) and the weekly
review (ADR-0040).

## Decision
1. **One read card, R0, on the PC only.** The Career agent gets one more tool,
   `career.read_gaps` (`local_only`). Its card is proposed from a "Plan this week" button on the
   Applications page and approved with a passkey on the PC. It reads Job Finder's matches at the
   clone's last fetched `origin/main` through the same reader Chat search uses: it never fetches,
   never touches the clone's working folder and never reads `profile.json` or `seen.json`. Of the
   best 30 eligible matches found in the last 7 days it keeps only their score, gap lines and
   tech stack (never the company, title, letter or link), plus the study guides' names. A gap
   line that looks like a key is left out and counted. The tool needs the Job Finder source on
   and is refused when the week has changed or the folder moved since the card was made.
2. **The local model groups, Syrion counts.** After approval, `gemma3:4b` (checked local, as
   for the project refresh) gets the distinct gap lines, numbered and fenced as data, and returns
   up to 5 topics, each with a short reason, the numbers of the lines it covers and up to 3
   steps. How many matches asked for a topic is counted by Syrion from the cited lines, never
   taken from the model. Topics citing no real line, repeated names and text that looks like a
   key are dropped. Syrion never picks another model: if the local one isn't running, can't load
   or answers with something unusable, the plan is the tech names the gaps mention most, counted
   by Syrion, and the page says why.
3. **Kept for the ISO week, in memory.** The plan is shown on the Applications page and kept
   until the week changes or the runtime restarts. No migration.
4. **Saving is an ordinary create card.** "Save as note" proposes `obsidian.create_note` for
   `02_Areas/Career/Study/<week>.md`: frontmatter, one heading per topic, how many matches asked
   for it, its reason and a checkbox per step, then the study guides' names. Text is one plain
   line each, with no wiki links or embeds. It never overwrites (a saved week is refused with
   `exists`), and if the folder isn't there it is refused with `no_study_folder`; Syrion never
   makes folders.
5. **In the brief, topic names only.** A "Study this week" switch in Settings, Morning brief
   (passkey, 90 days, needs the Job Finder source) adds a section with this week's topic names,
   read again on every open, and a Home reminder on a Monday until the week is planned. The phone
   sees it only while the phone switch is on. Steps, reasons and gap lines never leave the PC.

## Consequences
- One passkey a week turns the matches' gaps into a short plan the owner can save and tick off
  in Obsidian.
- The plan is only as good as Job Finder's gap lines and a 4B model's grouping; the counts and
  the "N of M matches" label keep it honest.
- No new dependency, no migration, nothing sent to a cloud model.
