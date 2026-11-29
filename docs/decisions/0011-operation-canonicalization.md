# ADR-0011: Canonical operations with rfc8785, integers only

**Status:** Accepted · **Date:** 2026-11-28

## Context
An approval is bound to the SHA-256 of an operation's canonical JSON (ADR-0004). The same
operation must always produce the same bytes, on every run and later in the browser that shows the
card. Canonical JSON is easy to get subtly wrong: key order by UTF-16 code units, string escaping,
and above all number formatting.

## Decision
- Serialize with the **`rfc8785`** package (Trail of Bits): pure Python, no dependencies, typed,
  maintained by a security firm. The RFC's test vectors run in our suite, so a regression in the
  library fails CI.
- **No decimal numbers in operations.** Values are strings, integers within ±(2^53 − 1), booleans,
  null, lists and string-keyed objects, nested at most 8 levels. Two numbers that look identical on
  a card can never hash differently, and the hardest part of RFC 8785 (ECMAScript number
  formatting) is never exercised.
- Timestamps are UTC strings to the second (`2026-11-28T21:00:00Z`); equivalent offsets produce the
  same hash.
- The gateway, not the agent, sets `schema_version`, `risk_tier`, `reversible` (both declared by
  the tool), `created_at`, `expires_at` and the 128-bit `nonce`.
- Card text may not contain bidirectional controls or invisible separators, so the text the owner
  reads is the text that was hashed.
- Expiry defaults to 5 minutes and cannot exceed 15. A canonical operation is at most 64 KiB.

## Consequences
- One small new dependency. Should it become unmaintained, the integer-only rule makes a local
  implementation small enough to write and test against the same vectors.
- Tools that need fractional values encode them as strings or scaled integers, which also makes the
  card unambiguous.
- Multi-item cards hash the sorted list of selected item hashes under a separate type tag
  (`syrion.approval-bundle`), so a bundle hash never collides with an operation hash.
