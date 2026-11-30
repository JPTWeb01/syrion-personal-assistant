# ADR-0003: Framework-free PHP relay

**Status:** Accepted · **Date:** 2026-11-28

## Context
The relay has a handful of endpoints (login, session, enqueue, dequeue, acknowledge, status,
health). The owner's portfolio uses CodeIgniter 4, which offers consistency but brings a larger
framework surface.

## Decision
Plain PHP 8.2 with PDO (prepared statements only), a small router, and minimal audited Composer
dependencies (a WebAuthn library, chosen in Phase 5). The code lives outside the web root behind a
thin front controller.

## Consequences
- Smallest attack surface; easy to audit; runs on any PHP 8 host.
- Security plumbing (routing, CSRF, rate limits, headers) is written and tested in-house. It is
  kept small and covered by PHPUnit tests.

## Notes
WebAuthn library candidates: `report-uri/passkeys-php` (maintained fork of `lbuchs/WebAuthn`, whose
last release was in 2024) and `web-auth/webauthn-lib`. To be evaluated in Phase 5.

**2026-11-30:** `report-uri/passkeys-php` chosen ([ADR-0024](0024-relay-design-and-webauthn-library.md)).
