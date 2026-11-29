# ADR-0013: Local dashboard login with passkeys, enrolled from the CLI

**Status:** Accepted · **Date:** 2026-11-29

## Context
The local dashboard is about to show real data (the audit log) and, in Phase 2c-2, sign approvals
(ADR-0004). It needs an owner login that has no password, can't be phished, and can't be set up by
anyone without access to the PC. The runtime listens on loopback HTTP only.

## Decision
- **The runtime serves the dashboard.** The static export is served from `http://localhost:8765`,
  the same origin as the API. Requests for pages on `127.0.0.1` are redirected to `localhost`; API
  requests are never redirected. The WebAuthn RP ID is `localhost`, which browsers treat as a secure
  context over HTTP.
- **Passkeys only, user verification required.** Discoverable credentials, `userVerification:
  required`, attestation `none`, algorithms EdDSA, ES256 and RS256. The signature counter must not
  go backwards when the authenticator keeps one.
- **Enrollment needs the PC.** `syrion passkey enroll` prints a one-time code (10 Crockford base32
  characters, valid 10 minutes; a new one cancels the old). The dashboard's `/enroll/` page
  exchanges it for a registration ceremony. The same command is the recovery path when every
  passkey is lost. Offline recovery codes arrive in Phase 3.
- **Sessions.** A 256-bit random token in an HttpOnly, SameSite=Strict cookie on `Path=/api`. Only
  its SHA-256 is stored. 15 minutes idle, 8 hours absolute. Revoking a passkey ends its sessions.
  No `Secure` flag and no `__Host-` prefix, because the origin is loopback HTTP.
- **State-changing requests** need an allowed `Origin` and a JSON body of at most 64 KiB, so a
  plain cross-site form can't post to them.
- **Throttling.** 10 failed logins or enrollments in 5 minutes refuse further attempts with 429; at
  most 30 new challenges per minute.

## Consequences
- The owner needs a shell on the PC to add a first or replacement passkey. That is the point: a
  remote attacker with a stolen session can't add their own passkey.
- The dashboard must be opened at `localhost`, not `127.0.0.1`; the redirect handles bookmarks.
- Losing every passkey is recoverable from the PC, so until Phase 3 the guidance is two passkeys
  on different devices rather than recovery codes.
- The remote dashboard (ADR-0010) will use its own RP ID and `__Host-` cookies over HTTPS; this
  record covers the local dashboard only.
