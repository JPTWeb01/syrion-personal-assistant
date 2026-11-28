# ADR-0004: Approvals are passkey signatures verified on the PC

**Status:** Accepted · **Date:** 2026-11-28

## Context
Approvals must be explicit, authenticated, one-time, scope-limited, time-limited and atomically
consumed, and must hold even if the relay is compromised.

## Decision
- Each operation is canonicalized (RFC 8785). Its SHA-256 hash is the WebAuthn **challenge**.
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
