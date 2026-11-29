# ADR-0004: Approvals are passkey signatures verified on the PC

**Status:** Accepted · **Date:** 2026-11-28 · **Amended:** 2026-11-29 (the challenge is the bundle
hash)

## Context
Approvals must be explicit, authenticated, one-time, scope-limited, time-limited and atomically
consumed, and must hold even if the relay is compromised.

## Decision
- Each operation is canonicalized (RFC 8785). Its SHA-256 hash is the operation's identity.
- The WebAuthn **challenge** is the bundle hash of the operations being approved
  ([ADR-0011](0011-operation-canonicalization.md)). A single operation is a bundle of one.
- The owner approves by producing a passkey assertion over that challenge on their device.
- The **runtime** verifies the assertion against public keys registered locally (RP ID, origin,
  counter, challenge), checks expiry and nonce, and consumes the approval in the same SQLite
  transaction that releases the operation for execution.
- The runtime only accepts approvals for operations **it** proposed and has pending.

## Consequences
- A compromised relay cannot forge, replay or alter approvals.
- Every approval needs a user-verification gesture (biometric or PIN), which is intentional
  friction. Multi-item cards ([ADR-0006](0006-multi-item-approval-cards.md)) reduce the number of
  prompts without broadening scope.
- The local and remote dashboards have different RP IDs (`localhost` and
  `syrion.josepaulotimbang.com`), so the owner registers passkeys for each and the runtime stores
  both sets of public keys.
- Residual risk from modified dashboard code is analysed in THREAT_MODEL T-03.

## Amendment (2026-11-29): the challenge is the bundle hash

The first version signed the raw operation hash. Phase 2c-2 signs the bundle hash instead, also for
one item, using the existing `syrion.approval-bundle` type tag from ADR-0011 rather than a new tag.

- **One code path.** Single and multi-item approvals are verified the same way.
- **Domain separation.** A bundle hash can never equal an operation hash, and login challenges are
  random, stored and single-use. A login assertion or an assertion over a bare operation hash is
  refused as an approval.
- **The challenge is not stored.** The runtime rebuilds it from its own records of the selected
  items when the assertion comes back. A deterministic challenge is safe here because each item
  can be approved only once, and the selection is checked again under the write lock.
- **One transaction.** The assertion is verified, the passkey counter advanced (conditionally, so a
  concurrent use is refused) and every item marked approved in the same `BEGIN IMMEDIATE`
  transaction. A refusal anywhere rolls all of it back, the counter included.
- Approvals record the approver as `passkey:<id>`.
