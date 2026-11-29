# ADR-0012: Hash-chained audit events, written in the same transaction

**Status:** Accepted · **Date:** 2026-11-28

## Context
The owner must be able to see, and trust, what the gateway allowed and refused (SECURITY §10). The
log lives in the same SQLite file as the approvals, on the same PC. It has to show any later edit,
must not drift from the state it describes, and must not become a second copy of the data the
gateway protects.

## Decision
- **One table, one chain.** `audit_events` has a consecutive `seq` from 1, `ts` (Unix seconds,
  UTC), `type`, `actor`, optional `approval_id` and `operation_hash`, `data` (canonical JSON),
  `prev_hash` and `hash`.
- **Hashed form, version 1.** `hash = SHA-256(rfc8785({"v": 1, "seq", "ts", "type", "actor",
  "approval_id", "operation_hash", "data", "prev_hash"}))`, lowercase hex. The first event's
  `prev_hash` is 64 zeros. A known-answer vector in the test suite pins this form; changing it
  means a new `v`, not an edit.
- **Same transaction.** The event is appended inside the transaction that makes the state change.
  `BEGIN IMMEDIATE` serializes appends, so the head read and the insert cannot race. `prev_hash` is
  unique, so a fork cannot be inserted even by a buggy writer.
- **Refusals are events too.** A refused proposal or step is recorded in its own transaction, with
  only safe identifiers: malformed ones are replaced, never logged.
- **No payloads.** Data is limited to identifiers, hashes, tool names, risk tiers and reason codes,
  at most 4 KiB, integers only (ADR-0011).
- **Database guards.** Triggers refuse `UPDATE` and `DELETE` on `audit_events`.
- **Verification** walks the chain in order and checks, per event: consecutive `seq`, the link to
  the previous hash, canonical `data`, and the recomputed hash. `syrion audit verify` runs it on a
  read-only connection.

## Consequences
- Editing, deleting or reordering any event before the newest is detected, and re-hashing an
  edited event breaks the next link.
- Removing the newest events is not detected by the file alone. The CLI prints the head hash so
  the owner can keep it elsewhere; anchoring it outside the PC (for example in the relay) is left
  to Phase 3.
- A failure to write the event fails the action. The gateway prefers refusing work to doing it
  unrecorded.
- Appends are serialized. At a personal assistant's volume this costs nothing measurable.
- SQLite cannot switch an existing file to WAL while other connections hold it, so migration
  switches the file to WAL once, before the runtime opens concurrent connections.
