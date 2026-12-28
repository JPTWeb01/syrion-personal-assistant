# Calendar setup: a Syrion calendar in the decoy account

Syrion's Calendar agent ([ADR-0067](decisions/0067-calendar-agent.md)) adds events to **one
calendar it makes in the decoy account**, called "Syrion", and only after you approve each card.
It can't read, change or delete any other calendar. You see its events on your personal account
by sharing that one calendar with yourself.

Do [MAIL_SETUP.md](MAIL_SETUP.md) first: Calendar uses the same decoy account and the same Google
Cloud project. It takes about 10 minutes, once, on the PC that runs Syrion.

## 1. Turn on the Calendar API

Sign in to <https://console.cloud.google.com> **as the decoy**, in the Syrion project.

1. APIs & Services → Library → search "Google Calendar API" → **Enable**.
2. Optional: Google Auth Platform → Data Access → **Add or remove scopes**, and tick
   `.../auth/calendar.app.created` and `.../auth/calendar.freebusy`. Syrion asks for them when you
   connect either way.

## 2. Connect Syrion

In a terminal in the repository:

```powershell
uv run --project services/runtime syrion calendar connect
```

This reuses Mail's sign-in client. If Mail isn't connected, add the path to the Desktop app client
JSON at the end, as for Mail.

1. Your browser opens Google's page. **Sign in as the decoy**, and tick both boxes: make its own
   calendars, and see when you're busy.
2. The terminal shows the address that signed in. Type `yes` if it is the decoy.
3. Syrion makes the "Syrion" calendar and keeps the sign-in in Windows Credential Manager
   (`Syrion/calendar-google`).

Restart Syrion if it was running.

## 3. See Syrion's events on your personal account

1. Open <https://calendar.google.com> **as the decoy**.
2. On the left, next to **Syrion**, open ⋮ → **Settings and sharing**.
3. Under **Share with specific people**, add your personal address with **See all event details**.
4. Accept the email in your personal account. The Syrion calendar then shows on your phone too.

## 4. Clash warnings from your personal calendar (optional)

1. Open <https://calendar.google.com> **as your personal account**.
2. Your calendar → ⋮ → **Settings and sharing** → **Share with specific people** → add the decoy's
   address with **See only free/busy (hide details)**.
3. On Syrion's **Calendar** page on the PC, under **Check for clashes**, type your personal
   address and press **Save calendars**.

Syrion then sees only when you're busy, never what the events are, and puts any clash on the card.

## 5. Test it

1. On the Calendar page, type `test event tomorrow 10am` and press **Suggest**.
2. Check the suggestion, then press **Add to Google Calendar**.
3. Approve the card under **Approvals**. Within a few seconds the event shows as "On Google
   Calendar", and in the Syrion calendar.
4. Press **Remove from Google Calendar** and approve that card to take it off again.

## Day to day

- `syrion calendar status` shows the account, the Syrion calendar and the calendars checked.
- `syrion calendar disconnect` ends the sign-in. The Syrion calendar stays in the decoy account;
  delete it there if you don't want it.
- If the Calendar page says the sign-in ended, run `syrion calendar connect` again. It finds the
  Syrion calendar it made before.
