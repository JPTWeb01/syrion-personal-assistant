# ADR-0067: The Calendar agent suggests events and adds them to a Syrion calendar once approved

**Status:** Accepted · **Date:** 2026-12-28 · **Builds on:** ADR-0026, ADR-0036, ADR-0052,
ADR-0064

## Context
The owner wants Syrion to put appointments and deadlines on Google Calendar, but only with their
approval. Their personal Google account holds everything that matters, so Syrion must never get
write access to it. The Mail agent (ADR-0064) already signs in to a **decoy** Google account,
read-only, through the owner's own desktop OAuth client.

Google offers a narrow permission, `calendar.app.created`: an app can make calendars and change
events only on calendars it made itself. A second one, `calendar.freebusy`, shows when calendars
are busy without showing what is in them.

Events can come from what the owner types (the Calendar page, Chat), from mail and from bills.
This ADR covers typed events. Suggestions from Mail and a receipt's due date come in a later
change, through the same suggestion step.

## Decision

### 1. One Syrion calendar in the decoy account
- `syrion calendar connect [FILE]` signs in to the decoy account with `openid email
  calendar.app.created calendar.freebusy` and nothing else: a sign-in that grants more is ended at
  Google and refused. It reuses Mail's OAuth client when FILE is left out, and Mail's flow (PKCE
  through a one-time listener on `127.0.0.1`).
- The terminal shows the account that signed in; anything but `yes` ends the sign-in at once.
- Syrion makes one calendar called "Syrion" there, or finds the one it made before. A different
  account forgets the old suggestions. The refresh token is kept apart from Mail's, in Windows
  Credential Manager as `Syrion/calendar-google`.
- The owner shares the Syrion calendar with their personal account to see the events there.
  Syrion never signs in to the personal account.
- `syrion calendar disconnect` ends the sign-in at Google. The Syrion calendar and its events
  stay in the decoy account.

### 2. Suggestions first
- A typed line ("dentist Friday 3pm") is turned into an event by a **local model only**, fenced
  as data, with no tools, its answer held to a schema and then checked like a typed event. With no
  local model, the line becomes an all-day suggestion for today, titled with the line.
- An event is checked strictly: a title, real dates (at most 31 days), both times or neither with
  the end after the start, and a reminder from a fixed list.
- Suggestions are kept in `syrion.db` (`calendar_events`, kept in backups). The owner changes or
  throws away a suggestion. Nothing reaches Google until its card is approved.
- In Chat, `/calendar <text>` makes a suggestion. It is never sent to a model.

### 3. Every change to Google is an approval card
- Two tools, `calendar.add_event` and `calendar.remove_event`: R1, reversible, approvable on a
  paired phone. Each names exactly one event, by Syrion's own 32-hex id (also its Google event id),
  and the Syrion calendar's id. Anything else in the operation is refused, and so is an event not
  in its checked form or a different calendar.
- The card says what will be written and where. Before proposing, Syrion checks for clashes with
  its own events and with busy times on the decoy's calendar and up to 5 calendars the owner adds
  (free/busy only), and puts any clash on the card. Clashes warn; they don't block.
- Once approved, the runtime runs the card in the background. Denied, a suggestion is thrown away
  and an added event stays. Expired or failed, the event goes back with a short reason for the
  owner. An event already on Google counts as added.
- The owner can withdraw a waiting card.

### 4. What each device can do
- On the PC: everything, including which calendars are checked for clashes (same origin only).
- On a paired phone, through the relay's envelope (`calendar.*`): list, suggest, change, throw
  away, propose, remove and withdraw. Not the clash calendars (`pc_only`).

### 5. Audit
- `calendar.suggested`, `calendar.discarded`, `calendar.added`, `calendar.removed`,
  `calendar.connected` and `calendar.disconnected`, with ids only: never a title, a place or a
  time.

## Consequences
- Syrion can't read, change or delete anything on the owner's other calendars, even with a stolen
  token: Google refuses it.
- The owner sees Syrion's events on the phone's Google Calendar once the Syrion calendar is shared.
- A clash on the personal calendar is only seen if its free/busy is shared with the decoy.
- One more consent screen permission and one more sign-in to look after. A sign-in that ends
  shows on the Calendar page, and `syrion calendar connect` fixes it.
