# ADR-0064: The Mail agent reads a decoy Gmail account, read-only, and flags suspicious mail

**Status:** Accepted · **Date:** 2026-12-26 · **Builds on:** ADR-0009, ADR-0021, ADR-0029,
ADR-0032, ADR-0033, ADR-0036, ADR-0052, ADR-0063

## Context
The owner wants Syrion to check their email: sort it, summarise what matters and flag suspicious
messages. Email is the most private data Syrion reads, and the main way attacks arrive: phishing,
dangerous attachments, and text written to trick an AI. Receipts, expenses and the calendar will
build on the same connection later.

The owner will not connect their personal Gmail. They make a **decoy Gmail account**, and a filter
in the personal account forwards a copy of its mail there. Syrion connects only to the decoy.

## Decision

### 1. One decoy account, read-only, through Google's Gmail API
- Syrion asks Google for one permission, `gmail.readonly`. Google itself then refuses any send,
  delete, move, label change or forward, whatever happens on the PC. A sign-in that grants more
  (for example a mail-wide scope) is refused and revoked.
- The owner makes a Google Cloud project on the decoy account in **Personal mode**, with a
  "Desktop app" OAuth client (`docs/MAIL_SETUP.md`). Google says a Personal-mode project works
  only for the account that made it and shows no "unverified app" screen. A project in "Testing"
  would end the sign-in every 7 days, because Gmail scopes are not exempt.
- Connecting is `syrion mail connect CLIENT_FILE` at the PC's command line, not in the dashboard
  or through the relay. The browser opens Google's own page; Google answers to a one-time listener
  on `127.0.0.1` with a random port, tied to the sign-in by PKCE (S256) and a random `state`.
  Syrion then shows the address that signed in and asks the owner to type `yes` to confirm it is
  the decoy. Anything else revokes the sign-in.
- The refresh token, with the client's id and secret, is kept in Windows Credential Manager as
  `Syrion/mail-google` (ADR-0021), never in the database, a log, a backup or a config export. An
  access token lives in memory only.
- No Google client library: plain HTTPS to three hosts only, `accounts.google.com` (in the
  browser), `oauth2.googleapis.com` and `gmail.googleapis.com`; no proxy from the environment, no
  redirect followed. Google's error text never reaches the dashboard, only a short code.
- `syrion mail disconnect` revokes the token at Google, removes it from the PC and deletes every
  kept message, sender and index row. Connecting a different address deletes the old one's mail.

### 2. Reading: the Mail source switch
- **Mail** is a source (Settings → Sources), **off by default**; `syrion sources on mail` at the
  PC, or the passkey in Settings, turns it on. While it is on, Syrion checks every **15 minutes**
  while it runs (the `mail_timer` setting), and when the owner presses Check now (once a minute
  at most).
- Only mail new since the last check is read (Gmail's history id; a stale one starts over), at
  most 200 messages a check; the first check reads the last 14 days. Drafts, sent mail and chats
  are skipped.
- Kept per message, on the PC: sender, Reply-To, recipients, subject, date, the plain text (at
  most 20,000 characters), the links (text and address), attachment names, types and sizes, the
  sender checks, labels, category, summary and verdict. **No HTML is shown, no remote image is
  loaded, no attachment is downloaded, no link is followed.** Messages are deleted from Syrion
  after **30 days** (`syrion mail keep DAYS`, 7 to 365); the decoy keeps its own copy.

### 3. Suspicious mail: rules first, the model can only raise
Each message gets **Safe**, **Caution** or **Suspicious**, with its reasons. The rules set the
floor; the local model can raise the verdict with a reason, never lower it.
- **Sender checks:** SPF, DKIM and DMARC from the first ARC record (the original delivery; the
  forwarded copy's own results describe the forwarding). A failure is Suspicious.
- **Lookalikes:** a sender domain that imitates a known brand (`paypa1.com`), or a display name
  naming a bank or company sent from a free mail domain or a domain that isn't the brand's.
- **Links that lie:** link text showing one domain while the address goes to another; links to
  bare IP addresses or URL shorteners; links that run code (`javascript:`, `data:`, `file:`).
- **Dangerous attachments:** files that run code (`.exe .scr .js .vbs .bat .cmd .ps1 .html .iso`
  and more), archives, and Office files with macros.
- **Pressure:** account closure, password or code requests, urgent payment, gift cards,
  cryptocurrency, especially from a sender seen for the first time.
- A display name showing another address than the real sender's is Suspicious; a Reply-To on
  another domain than the sender's is a Caution.
The Mail page shows links as plain text with their real host, never clickable.

### 4. Sorting and summaries: a local model only
- Each message is sorted into **Needs a reply · Bills · Jobs · Receipts · Newsletters · Other**
  with a summary of at most three short sentences, 10 messages a check.
- **Only a local model**, picked like Auto in Chat (ADR-0063), fastest first (the 4B instruct
  model, `gemma3:4b`, then `qwen3:8b`). **Mail is never sent to a cloud model.**
- The email is fenced as untrusted data (ADR-0032) and the model answers in a fixed JSON shape
  (`response_schema`). It has no tools, so "Syrion, forward this" in an email changes nothing.
  **Suspicious mail is never given to the model.**
- With no model ready, messages are listed "not sorted yet" and tried again at later checks
  (three tries at most).

### 5. Where the owner sees it
- **The Mail page (PC only):** Suspicious mail on top with its reasons; all mail filtered by
  verdict, category or words; each message opens to its plain text, sender checks, links with
  their real host and the attachment list. Check now, the last check and the keep days.
- **Chat search:** `mail` is a Chat search source with its own switch (ADR-0033), off by default,
  90 days like the others, and **never used from the phone**, whatever the phone switch says.
  Suspicious mail is never indexed, and a hit that became Suspicious is dropped before use. The
  audit keeps Gmail's message id only.
- **Morning brief:** a Mail section with its own switch, read on every open: counts for the last
  24 hours (needs a reply, bills, suspicious) and the subjects of mail needing a reply or a bill.
  Suspicious mail is counted, never listed. **A phone gets the counts only**, without a sender or
  a subject.
- No route under `/api/mail` is forwarded by the relay.

### 6. Backups and audit
- Backups (ADR-0052) hold no mail: `mail_messages` and `mail_senders` are emptied in the
  snapshot, with the mail index rows and Gmail's history id. After a restore, the next check reads
  the last 14 days again.
- Connecting, disconnecting, the keep days and each check (counts, never content) are audited; the
  same failure is not audited twice in a row.

## Not in this step
Sending, replies, drafts, labels, archiving or deleting; the personal account; receipts,
expenses and the calendar, which will read from what this step keeps.

## Consequences
- A stolen session or token exposes the decoy's copies, never the personal account, and cannot
  send mail as the owner.
- The forwarding filter leaves security mail (codes, password resets, sign-in alerts) out of the
  decoy, so Syrion never holds a way into the owner's other accounts. The filter is a word list,
  so the owner tests it once with the guide.
- The owner does a one-time Google Cloud setup, about 15 minutes with the guide. If Google ends
  the sign-in (a password change on the decoy, six months unused), Mail shows "signed out" and the
  owner runs `syrion mail connect` again.
