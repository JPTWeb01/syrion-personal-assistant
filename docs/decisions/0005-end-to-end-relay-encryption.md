# ADR-0005: End-to-end encryption of relay payloads

**Status:** Accepted · **Date:** 2026-11-28

## Context
Conversations, notes and approval details would otherwise be stored readable on shared hosting,
where backups are weekly and five other sites share the account.

## Decision
- Devices are paired at home through the local dashboard. Each side has an X25519 key pair
  (browser: WebCrypto, non-extractable). Pairing is confirmed with a short code shown on both sides.
- Envelopes are encrypted with AES-256-GCM using keys derived via HKDF. Associated data covers the
  type, sequence number and timestamp. Sequence numbers prevent replay and reordering.
- The relay stores ciphertext plus minimal routing metadata, with TTLs. Devices can be revoked one
  at a time.

## Consequences
- A relay database leak exposes no content. Timing and size metadata remain visible.
- More Phase 5 work: pairing UX, key storage, re-pairing after browser data is cleared.
- This does **not** protect against modified dashboard JavaScript served by a compromised host. See
  THREAT_MODEL T-03 for the mitigations (integrity monitor, local-only R2 operations).
- WebCrypto X25519 support is confirmed for the target browsers in Phase 5. If it is missing, the
  fallback is ECDH P-256.
