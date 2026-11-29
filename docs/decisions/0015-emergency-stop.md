# ADR-0015: A persisted emergency stop, checked inside every gateway transaction, resumed only with a passkey

**Status:** Accepted · **Date:** 2026-11-29

## Context
SECURITY §9 asks for an emergency stop that blocks every new operation, cancels what is waiting,
says what could not be cancelled, survives a restart (S-09) and needs a deliberate passkey action to
resume. Phase 2d-2a builds the stop itself, with the command line and the local dashboard as
triggers. The tray icon and the global hotkey follow in 2d-2b, and the remote dashboard in Phase 3.

A stop that is only checked at the start of a request can lose a race: an operation already past
the check could still be approved or consumed after the stop. A stop flag kept in memory would
be gone after a restart. And a resume that any session could trigger would let a stolen cookie
undo the stop.

## Decision
- **A history table, not a single flag.** Migration 0006 adds `emergency_stops`, with one row per
  stop: id, source (`cli`, `dashboard`, `tray`, `hotkey`), an optional reason, `engaged_at`, and
  `resumed_at` with `resumed_by` once it ends. The stop is on while a row has no `resumed_at`.
  Triggers allow only one active stop, refuse deletes, and allow only one update: setting
  `resumed_at` and `resumed_by` on the active row, once. Each stop has its own id, so a resume
  signature names exactly one stop.
- **Checked inside the transaction.** The gateway reads the flag inside the `BEGIN IMMEDIATE`
  transaction of propose, bundle challenge, approve (before the signature is checked) and consume.
  A refused step uses the code `stopped`, which the approvals API returns as 423. Engaging takes
  the same write lock, so every step either finished before the stop or sees it. `execute` checks
  again after consuming, so a stop that lands between consume and run marks the operation failed.
  Deny, cancel and expire still work while stopped: they only take authority away.
- **Engaging is one transaction.** It inserts the row, cancels every pending and approved operation
  with the reason `emergency_stop`, lists consumed operations as in flight (at most 100), and writes
  `stop.engaged` and one `approval.cancelled` for each cancellation. Engaging again while stopped
  changes nothing and writes `stop.repeated`. The reason is shown to the owner but never written to
  the audit log, like every other free text. Listeners run after commit, for Phase 3 to interrupt
  running tasks. A failing listener is logged and doesn't undo the stop.
- **Engaging needs little.** `syrion stop [--reason TEXT]` needs no login, because whoever is at the
  PC can already stop the process. The dashboard's Stop button needs a session and the same-origin
  checks. There is no confirmation: a stop only takes authority away.
- **Resuming needs a passkey.** The challenge is
  `sha256(canonical({"type": "syrion.resume", "version": 1, "stop": id}))`. The type name keeps
  it apart from approval challenges, and the id ties it to one stop. `POST /api/stop/resume/options`
  returns the active stop's id and WebAuthn options. `POST /api/stop/resume` checks, in one
  transaction, that a stop is active, that it is the named one, and the signature (which advances
  the sign counter). It then records `resumed_by` and writes `stop.resumed`. Refusals write
  `stop.resume_refused` with a code (`not_stopped`, `stale_stop`, `verification_failed`). There is
  no command-line resume.
- **The dashboard** checks the stop every 10 seconds while signed in. A red banner on every page
  says since when, from where, the reason, and what was already running, and offers Resume with
  passkey.

## Consequences
- An operation that was already running when the stop came is not interrupted yet. It is listed
  so the owner knows. Phase 3's task runner registers a listener to cancel it.
- Cancelled requests stay cancelled after a resume. Agents must propose them again.
- The history of stops is kept for good. It is small: one row per stop.
- A stop made at the PC while the owner is away can only be ended by someone with a registered
  passkey. Losing every passkey means `syrion passkey enroll` at the PC first, as for any other
  passkey action.
- Someone who can write the database file can clear the flag. The service account and file ACLs
  (Phase 2d-3) are the defence, as for the audit log.
