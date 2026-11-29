# ADR-0006: Multi-item approval cards with exact, individually approved items

**Status:** Accepted · **Date:** 2026-11-28 · **Amended:** 2026-11-29 (limit of 10, all or nothing)

## Context
Approving every read individually leads to approval fatigue and rubber-stamping, which undermines
the protection it is meant to give. Blanket or standing permissions are forbidden.

## Decision
One card may list several **exact** operations from the **same agent**:
- Each item is shown in full (all twelve fields) and keeps its own approval record, hash and expiry.
- The owner can deselect items. The passkey signs the hash of the selected list.
- No wildcards, patterns, directory-wide scopes or future operations.
- **R2 (high-risk) operations are never batched.**
- At most **10 items** per card, so one card stays readable. Each item appears once.
- Approval is **all or nothing**: if any selected item is unknown, changed, expired or already
  decided, nothing is approved and the owner reloads the card.
- Denying is per item and needs only the session, because it can only take authority away.

## Consequences
- Fewer passkey prompts with no broader scope.
- The UI must keep long cards readable, especially on mobile (collapsible item details, with the
  risk summary always visible).
