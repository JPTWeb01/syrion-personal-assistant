# ADR-0037: Deadlines in the morning brief, from one Renewals note

**Status:** Accepted · **Date:** 2026-12-03 · **Builds on:** ADR-0036

## Context
The owner keeps renewals and other deadlines (hosting, domains, insurance, documents) in their
head or scattered across notes, and a missed one costs money. ADR-0036 gave Syrion a read-only
morning brief behind standing switches. The roadmap asked for deadlines in that brief, with
reminders 30 and 7 days ahead. Deadlines often sit next to amounts and account numbers, which are
financial data and must not travel to a phone or be shown where they aren't needed.

## Decision
1. **One note is the source.** The brief reads only `02_Areas/Renewals.md`, one line per deadline:
   a list item that starts with a date, `- 2027-01-14 Hostinger renewal`. A ticked line
   (`- [x] ...`) is done and ignored. Lines without a valid date are ignored. At most 500 dated
   lines are looked at. The note is read through the same vault reader as every other note, so a
   note marked restricted, or anything in `99_Restricted`, is never read. Syrion doesn't write the
   note on its own: the Notes page offers a "Use renewals template" button that fills the New note
   form, and creating it is the ordinary create card the owner approves with a passkey on the PC.
2. **Dates and names only.** Before a line leaves the reader, amounts with a currency sign or code
   (`$143.88`, `PHP 2,500`, `40 CAD`), decimal amounts (`15.99`), "per year" style suffixes and any
   run of four or more digits (card, account and phone numbers) are cut out of the name, together
   with control characters. What remains is capped at 120 characters. Nothing else from the note
   is kept.
3. **Its own switch.** "Deadlines" is a fourth brief switch beside Job Finder, Phone inbox and
   Project notes: off by default, turned on with a passkey on the PC, it lasts 90 days, turns off
   at once, needs the vault source and is audited like the others (`brief.enabled`,
   `brief.disabled`, `brief.expired`). The brief's allowlist stays empty.
4. **What the brief shows.** Open lines due within 30 days, plus anything overdue, soonest first,
   at most 20, each marked overdue, soon (7 days or less, today included) or ahead. Lines further
   out are only counted. The day is the PC's local day the brief was built for. With the switch on
   but no note, the section says so and points to the Notes page.
5. **Reminders are a banner, not a timer.** Home shows a red banner above the brief for every
   overdue or soon line. It comes from the same brief, so it shows on a paired phone only while
   "Also on my phone" is on, and phone trimming drops deadlines last. Ticking the line and pressing
   Refresh (or the next day's brief) takes it away. There is no background timer, no scheduled
   job and no push notification.

## Consequences
- The owner gets renewals in front of them every morning without any money detail leaving the
  note. An amount written in an unusual way (words, a currency the patterns don't know) could stay
  in a name; the template asks for names only, and the brief never reaches a model.
- A reminder is only seen when the dashboard is opened. Push notifications would need a channel
  off the PC and are left for a later decision.
- Inbox sorting, the website check and the weekly project review follow as Parts 7c, 7d and 7e.
