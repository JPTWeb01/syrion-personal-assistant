# ADR-0028: Keep the browser-served remote dashboard; no packaged client for remote high-risk approvals yet

**Status:** Accepted · **Date:** 2026-12-01

## Context
THREAT_MODEL T-03 (modified dashboard code served by the host) was left at **M**, with Phase 5 to
decide whether a packaged client is needed for remote R2 approvals (ADR-0027, open question 1).
Phase 5d is now live:

- The first deploy matched its release manifest, and the runtime's integrity monitor recorded one
  `relay.site_checked` with state `ok` (2026-12-01) and no mismatch since. It audits only changes
  of state, so a silent log means every check passed while the runtime ran.
- R2 stays local-only: `syrion relay r2 allow` has never been run.
- No remote approval has happened yet. Nothing makes approval requests until cloud keys are set or
  the Phase 7 agents exist, and cloud chat messages are R2 (ADR-0022).
- The relay load is negligible on the host ([benchmark](../benchmarks/2026-12-01-relay.md)).

The question is whether the remaining gap, a host that serves altered code only to the phone while
the PC sees the deployed files, is worth closing now.

## Options
- **Installed PWA with pinned assets.** A service worker does not pin anything: the browser re-fetches
  the worker script from the server on navigation, no more than a day apart, so whoever
  controls the host can replace it. It adds install friction and an update path without removing
  the gap. Rejected.
- **A small native shell** (Android app or similar) bundling the dashboard, updated only by a
  signed release. It would close the gap, but it needs signing keys, a store or sideloading, its
  own release process and a second client to keep in step with the browser one, for an approval
  flow that has not been used once. Deferred.
- **Keep the browser client and the current controls.** Accepted.

## Decision
- The remote dashboard stays browser-served from the relay subdomain, with the controls in T-03:
  the runtime executes only operations it proposed, R2 is local-only by default, the integrity
  monitor gates remote approve and resume, and the strict CSP and HSTS stay.
- The owner keeps R2 on the PC (`syrion relay r2 deny`, the default). Turning it on is a deliberate
  choice to accept T-03's residual risk for that convenience.
- T-03 stays at **M** and is no longer an open question for Phase 5.

## Revisit when
- the owner wants to approve R2 operations from the phone routinely (cloud chat or Phase 7 agents),
- the integrity monitor ever records a mismatch that a deploy does not explain,
- the relay moves off shared hosting (THREAT_MODEL open question 2, at the 2027-01-14 renewal), or
- Phase 10 packaging adds a signed release process a native shell could reuse.

## Consequences
- No new client, build or release process now.
- A phone can approve R1 operations and deny or stop anything; R2 cards tell the owner to
  approve on the PC.
- The monitor's evidence is short so far (one day). The revisit list, not a date, decides when to
  look again.
