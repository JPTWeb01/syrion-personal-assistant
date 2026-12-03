# ADR-0039: The website check, a read-only look at the owner's sites from the PC

**Status:** Accepted · **Date:** 2026-12-03 · **Builds on:** ADR-0014, ADR-0036, ADR-0037

## Context
The owner runs several public sites. The roadmap asked Syrion to notice when one stops loading
or its padlock (TLS certificate) is about to expire, before a visitor does. A check that fetches
addresses on a timer is a request-maker: if the list could be changed by a stranger, a phone or
injected text, it could be pointed at the home network, at a router's admin page or at a cloud
metadata address. The repository is public, so the owner's sites are not written into it.

## Decision
1. **A Websites page, on the PC only.** It lists up to 20 sites, each with a tick (checked on a
   timer or not), how often (every 15 minutes, hour, 6 hours or once a day; one hour by default),
   Check now (at most once a minute per site) and remove. Ticking, the timer and removing take
   effect at once with the dashboard session. **Adding** a site needs a fresh passkey assertion
   from one of the PC's passkeys over a challenge naming the address, valid for 5 minutes and
   used once. The relay never forwards these routes; a phone sees the sites only in the brief.
   Adding, changing and removing are audited (`websites.added`, `websites.changed`,
   `websites.removed`).
2. **Only https home pages, by name.** An address is stored as `https://<host>`: `http://`, any
   path, query, port other than 443, user name and IP literal are refused. Before connecting,
   every address the name resolves to must be public (not private, loopback, link-local, shared,
   reserved or multicast, including IPv4-mapped forms); after connecting, the peer address is
   checked again. Redirects are not followed.
3. **A check only reads.** It opens TLS with the system's trust store and full name checking,
   notes the certificate's expiry, sends one `GET /` with a Syrion user agent, no cookies and no
   credentials, and reads only the status line (up to 8 KB). It never signs in, sends a form,
   follows a link or keeps the page. A 4xx or 5xx answer, a failed name lookup, a timeout
   (10 seconds), a refused connection or a bad certificate counts as down.
4. **Status.** Up (green); Padlock soon (amber) at 14 days or fewer; Padlock expiring (red) at 7
   or fewer; Down (red). The last 24 checks of each site are kept and shown as dots. A change of
   state is audited as `websites.state_changed` with the address, the state and the reason code.
5. **The timer runs in the runtime, on the PC.** It looks once a minute for ticked sites that are
   due, while Syrion runs; nothing runs on the relay or Hostinger. During an emergency stop the
   timer skips its checks and adding and Check now are refused; unticking and removing still
   work.
6. **In the brief, under its own switch.** A Websites switch in Settings, Morning brief (passkey,
   90 days, no source needed) adds a section such as "3 of 4 sites up" with the sites that need a
   look. Unlike the rest of the brief it is read again on every open, from the record of the last
   checks, so a site that went down since the morning shows. A ticked site that is down or whose
   padlock has 7 days or fewer raises a red banner on Home. Like the deadline banner, it comes
   from the brief, so it needs the switch on and also shows on a paired phone while the phone
   switch is on.

## Consequences
- The owner adds their sites once, at the PC, with a passkey; nothing about them is in the
  repository.
- A check only proves the home page answers over valid https. A page that loads but shows an
  error message counts as up; expected page text and domain-name expiry are left for later.
- No push notification: a problem shows on the Websites page, in the brief and as the Home
  banner the next time the dashboard is opened.
- The weekly project review follows as Part 7e.
