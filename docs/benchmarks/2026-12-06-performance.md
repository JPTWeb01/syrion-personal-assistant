# Performance check: 2026-12-06 (Phase 10c)

**Machine:** Ryzen 7 3700X, 48 GB RAM, Windows 11 Pro, the runtime on Python 3.13.
**Method:** a throwaway database filled with more than Syrion is expected to hold after five years
at the owner's pace. Every dashboard `GET` route was timed through the API (best of 3), and search
was timed at its cap. The scripts were one-off and are not kept. The numbers are from this PC and
show the size of each change, not a guarantee.

## The data

| What | Rows |
|---|---|
| Audit events (hash-chained, 8 agents and the owner) | 100,000 |
| Operations and approvals | 20,000 each |
| Conversations / chat messages | 2,000 / 40,000 |
| Search index (1,000 notes, 768-dimension vectors) | 20,000 passages (the cap), 87 MB |

## Results

| Route or action | Before | After | Change |
|---|---|---|---|
| `GET /api/agents` (Agents page) | 1,047 ms | 110 ms | migration 0015: two indexes |
| Search by meaning at 20,000 passages | 660–930 ms | 31 ms (about 200 ms for the first after a change) | numpy matrix product, vectors kept in memory |
| `GET /api/audit/verify` | 5,135 ms | 4,643 ms | none, see below |
| Every other `GET` route (25) | under 20 ms | under 20 ms | none needed |

**Agents page.** Each agent's approvals and audit events were found by reading most of both
tables, 8 times per page. Migration 0015 adds `ix_approvals_agent_updated` and
`ix_audit_events_actor_type_ts`; a test checks that no query on that page reads a whole table.
It changes no row and leaves the audit log's append-only triggers as they are.

**Search.** Each question scored every passage in plain Python and read every allowed id again.
The vectors are now loaded once into a numpy matrix and scored together; the ranking is the same,
and a test compares it with the plain definition (ADR-0033, *Changed in Phase 10*).

## Left as they are

- **Verifying the audit log** recomputes the hash of every event, on purpose: that is what makes
  the check worth anything. About 5 s at 100,000 events, from a button the owner presses.
  Skipping events would weaken it, so it stays linear.
- **Rebuilding the search index** recounts the index for the caps after each note: about 19 ms
  per note at the start and 86 ms near the cap, 57 s in all for 1,000 notes. It runs in the
  background, only on a rebuild or for changed notes.

## Migration tests added

- Every migration, 0001 to 0015, goes down one step and back up on its own.
- Rows written at 0014 (audit events, operations, approvals, a conversation and its message, a
  setting) are identical after the upgrade to head. The audit chain still verifies, and
  `UPDATE`/`DELETE` on it are still refused.
- The backup tests read the newest revision from the migrations instead of a fixed `"0014"`.
