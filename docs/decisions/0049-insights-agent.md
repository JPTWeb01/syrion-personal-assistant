# ADR-0049: The Business Intelligence agent, the week's numbers counted from Syrion's own records

**Status:** Accepted · **Date:** 2026-12-04 · **Builds on:** ADR-0023, ADR-0039, ADR-0040, ADR-0041, ADR-0047

## Context
Syrion already keeps what an owner would want in a weekly summary: each website's last checks
(ADR-0039), the cloud ledger (ADR-0023) and the local model log, every approval card and what came
of it, the applications as last loaded (ADR-0041), the week's project review with commits per
repository (ADR-0040), and the Tasks items marked done (ADR-0047). They are spread over five
pages. The roadmap's Business Intelligence agent should bring them together without a new store,
a model or anything leaving the PC.

## Decision
1. **A Business Intelligence agent with one tool.** It may propose `obsidian.create_note` (R1,
   never overwrites) and nothing else (S-08).
2. **Counting needs no card.** The Insights page asks for the last 7 days, counted on each load
   from the database and what other agents already keep in memory: per site, the kept checks that
   weren't down, the average response time of those that answered, the latest state and padlock
   days; per model, requests, errors, tokens and what was charged, cloud reservations left out and
   the local model log included; per agent, cards made, run, denied and failed; Tasks items marked
   done (the Productivity agent's executed `obsidian.edit_note` cards); applications by status and
   how many need a follow-up, only if the Applications page loaded them since the runtime started;
   commits per project, only if this week's project review was made. No model runs, nothing is
   stored and nothing is sent anywhere.
3. **Save as note.** The page sends only `save`, with no text or path. The agent writes the numbers
   as tables in a new note `04_Reviews/<week> Insights.md` (for example `2026-W49 Insights.md`),
   holding counts, site addresses, model and project names, never a company, role or note text.
   The folder must already exist; Syrion never makes it. A second save in the same week is refused
   before any card (`exists`), so nothing is overwritten. Link and table characters in names are
   broken up.
4. **An Insights page, on the PC only.** A WebSocket (session and Origin checked, frames of at most
   256 characters) carries save and cancel. The relay has no message for it.

## Consequences
- One page answers "how did the week go" from records Syrion already keeps, with no new ledger.
- The applications and project sections are only as fresh as their own pages' last load; the page
  says where to load them.
- Website numbers cover each site's last 24 checks, which may be more or less than 7 days
  depending on how often it is checked; the page says so.
