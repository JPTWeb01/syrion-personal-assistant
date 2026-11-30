# ADR-0024: The relay: ciphertext queues, a hashed device token, passkey login from keys the runtime pushes, and `report-uri/passkeys-php`

**Status:** Accepted · **Date:** 2026-11-30

## Context
Phase 5 puts the relay on Hostinger shared hosting (ADR-0002, ADR-0003, ADR-0010). The host is
untrusted: five other sites share the account, backups are weekly, and the relay must be safe to
leak. ADR-0003 left the WebAuthn library to Phase 5. ADR-0005 says envelopes are end-to-end
encrypted; this ADR fixes what the relay itself stores and checks.

## Decision
- **Envelopes are opaque.** `{v, kind, device, seq, ts, nonce, ct}` (JSON Schema in
  `packages/contracts/relay`). The message type is inside the ciphertext, not beside it, so the
  relay sees only the direction (`in`, `out`, `status`), the device, a sequence number, a
  timestamp and the size. The relay refuses a `seq` already queued and a `ts` more than 5 minutes
  off; the receiving end does the real replay and MAC checks (S-12).
- **Three queues.** Inbox (browser to runtime) and outbox (runtime to browser) rows are deleted
  when acknowledged or after 15 minutes. Status is one row per device, overwritten only by a newer
  `seq`, kept 10 minutes. `bin/relay purge` deletes what has expired, from cron.
- **The runtime authenticates with a 256-bit device token**, stored on the relay as a SHA-256 only.
  It is set first with `bin/relay token HASH` and rotated with `PUT /api/runtime/token`. Runtime
  routes refuse any request with an `Origin` header.
- **The relay never enrolls anything.** The runtime verifies passkey registrations at home and
  pushes the public keys (`PUT /api/runtime/credentials`); it also pushes the paired device IDs.
  Someone who controls the relay can't add a passkey or device that the runtime will trust, and
  revoking at home removes it from the relay, ending its sessions.
- **Owner login** is a passkey assertion with user verification, against a single-use challenge
  stored server side for 2 minutes. Only ES256 and RS256 (2048 bits or more) keys are accepted.
  Sessions are `__Host-` cookies stored as SHA-256, 15 minutes idle and 8 hours absolute, with an
  HMAC CSRF token. Every failure is the same `401 login_failed` and counts toward the limits.
- **Library: `report-uri/passkeys-php` 2.0.1**, pinned, with `composer audit` in CI.
- **Rate limits** in MySQL with fixed windows, keyed on `REMOTE_ADDR` (a keyed hash, never the
  address itself). Forwarded headers are ignored: they can't be trusted on shared hosting.
- **Tests run against real MySQL 8.4 and MariaDB 11.4 on PHP 8.2 and 8.4**, in Docker, with PHPStan
  at level 9. Hostinger can change either version.

## Alternatives
- **`web-auth/webauthn-lib`**: complete and well maintained, but pulls in Symfony components and
  a dozen other packages, too much surface for one assertion check. Rejected.
- **`lbuchs/WebAuthn`**: the original of `report-uri/passkeys-php`, last released in 2024.
- **Writing WebAuthn verification in-house**: rejected; the library is small enough to audit.
- **Registering passkeys on the relay**: rejected; a compromised relay could then add its own.

## Consequences
- A leaked relay database holds ciphertext, hashes and public keys only.
- The relay can still delay, drop or reorder envelopes and see traffic timing and sizes; the
  runtime and browser detect forgery, replay and reordering, not suppression.
- The owner's first remote login needs the runtime to have pushed credentials, so the PC must be
  on and connected at least once after enrolling a passkey for the relay's RP ID.
- Polling keeps a session alive, so an open dashboard tab stays signed in until the 8-hour limit.
- The status upsert uses `VALUES()`, deprecated in MySQL 8.0.20+ but still supported and the only
  form both MySQL and MariaDB accept. Revisit if a MySQL release removes it.
- The `.htaccess`, deploy and integrity monitor come in 5d; the runtime client and pairing in 5b.

Supersedes the library note in ADR-0003.
