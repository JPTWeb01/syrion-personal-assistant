# ADR-0006: Multi-item approval cards with exact, individually approved items

**Status:** Accepted · **Date:** 2026-11-28

## Context
Approving every read individually leads to approval fatigue and rubber-stamping, which undermines
the protection it is meant to give. Blanket or standing permissions are forbidden.

## Decision
One card may list several **exact** operations from the **same agent**:
- Each item is shown in full (all twelve fields) and keeps its own approval record, hash and expiry.
- The owner can deselect items. The passkey signs the hash of the selected list.
- No wildcards, patterns, directory-wide scopes or future operations.
- **R2 (high-risk) operations are never batched.**

## Consequences
- Fewer passkey prompts with no broader scope.
- The UI must keep long cards readable, especially on mobile (collapsible item details, with the
  risk summary always visible).
