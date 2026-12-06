# Security audit, Phase 10b

**Date:** 2026-12-05 · **Scope:** the runtime, dashboard and relay at `main` ef1c20b (which
includes the Phase 10a backups), checked against [THREAT_MODEL.md](../THREAT_MODEL.md) T-01 to
T-41 and the required tests in [SECURITY.md](../SECURITY.md) §15 · **Method:** each control the
threat model claims was looked up in the code and its tests; the dependency, licence and secret
scans CI runs were run again on the owner's PC; the owner's PC itself was inspected read-only.

## Summary

The controls the threat model relies on exist and are tested. The scans found no known
vulnerability left, no leaked secret and no licence problem beyond the one already recorded. Four
documentation claims were stronger than the code, and the tray log had no size limit; those are
fixed in this change. One control, the separate runtime account (ADR-0017), was never applied on
the owner's PC. That is the one open decision (F-01).

| # | Finding | Severity | Status |
|---|---|---|---|
| F-01 | The separate `syrion-runtime` account and the ACL on its data folder (ADR-0017, T-10, T-18) are not applied on the owner's PC: Syrion runs as the owner, and `C:\Users\Kishakensie\.syrion` is readable by SYSTEM, Administrators and the owner | Medium | **Owner to decide** |
| F-02 | The tray log (`tray.log`) had no size limit, though T-21 claimed disk quotas for logs | Low | Fixed: rolls over at 5 MB, 3 old files kept (`test_the_log_file_is_capped`) |
| F-03 | T-04 claimed "lockout alerts"; none exist. Failed sign-ins are rate limited and written to the audit log (`auth.login_failed`), with no alert | Low | Claim corrected; an alert is a candidate for later |
| F-04 | T-19 claimed a periodic export of the audit chain head; it is not built. The chain is inside the daily backup (ADR-0052) | Low | Claim corrected; open question 3 stays open |
| F-05 | S-16 (web tools refuse private addresses) was in the evidence table in place of its evidence, and missing from the list of required tests | Info | Fixed: requirement listed, evidence row added |
| F-06 | `minimatch` 11.0.6–11.0.9 (GHSA-3924-r96c-gp9w, low), a lint-time dependency | Low | Fixed: 11.0.10 in `package-lock.json` |
| F-07 | Both security documents still said "Phase 0 proposal" | Info | Fixed: status updated |

## F-01, the runtime account: the decision

**What the design says.** ADR-0017 and DEPLOYMENT step 1: Syrion runs as a separate Windows
account, `syrion-runtime`, and `scripts/windows/Set-SyrionAccess.ps1` limits
`%ProgramData%\Syrion` to that account. Then a program running as the owner can't read Syrion's
database or change its files directly; it has to go through the API, which needs a passkey
session.

**What the PC has (checked read-only on 2026-12-05).** `whoami` is the owner's account, there is no
`syrion-runtime` account, the machine has no `SYRION_DATA_DIR`, and the data folder is the default
`C:\Users\Kishakensie\.syrion` with the permissions it inherits from the user profile.

**What still protects the data.** The API listens only on 127.0.0.1 and needs a passkey session
(S-15, T-12); keys are in Windows Credential Manager (DPAPI); file tools check every path against
the allowed folders (S-01 to S-03); and the profile folder is closed to other standard users of
the PC.

**What is missing.** The second layer against a program that runs as the owner: it can read the
database and the audit log directly. T-18 rates this residual risk Medium either way, because such
a program can also drive the owner's browser.

**Options.**

1. Apply ADR-0017 as designed: make the account, move the data to `%ProgramData%\Syrion`, run
   the access script, and start Syrion as that account. Strongest; it changes how Syrion starts
   (the tray runs as another user), so it belongs with the Phase 10 installer, which can do it
   in one tested step.
2. Keep running as the owner and record the gap as accepted in ADR-0017.

**Recommendation:** option 1, done by the installer in Phase 10, not by hand now. Until then the
gap is as described above.

## Threat-by-threat

"Code" means the control was found where named; "tested" means a test exercises it and passes.

| Threat | Control checked | Verdict |
|---|---|---|
| T-01, T-02 | End-to-end encrypted envelopes, MAC and sequence checks; the relay stores only ciphertext (S-12) | Code, tested |
| T-03 | Approvals signed by the passkey over the operation's hash; R2 remote approvals limited (ADR-0028) | Code, tested |
| T-04 | Passkeys only; relay rate limits per address (stored as an HMAC) and overall, 429 (`RateLimiter.php`, `App.php`); `auth.login_failed` audited | Code, tested; no alerts (F-03) |
| T-05 | Runtime cookie `HttpOnly`, `SameSite=Strict`; relay cookie `__Host-syrion`, `Secure`, `HttpOnly`, `SameSite=Strict`; sessions 15 min idle, 8 h total | Code, tested |
| T-06 | Relay rate limits and TTL purging (`Purger.php`) | Code, tested |
| T-07, T-08, T-09 | Gateway: operations only from an agent's allowlist, approval bound to the exact parameters, consumed once (S-05 to S-08, S-10) | Code, tested |
| T-10 | Path canonicalization, `..`, links, ADS, UNC refused (S-01 to S-03) | Code, tested; ACL layer missing (F-01) |
| T-11 | Web tools: public addresses only, checked again on connect, no redirects (S-16); Ollama only on a loopback address (settings validator) | Code, tested |
| T-12 | Loopback binding, Host and Origin checked (S-15) | Code, tested |
| T-13 | Cloud sends only through a consumed approval, to the approved provider and model (S-04) | Code, tested |
| T-14 | Log redaction, the CI bundle check, Gitleaks (S-11) | Code, tested; Gitleaks clean |
| T-15 | Usage tracking and caps (`llm/usage.py`, `api/usage.py`) | Code, tested |
| T-16 | Locked dependencies, pip-audit, npm audit, composer audit, Dependabot, SBOM; voice models pinned by SHA-256 | Code; scans clean (below) |
| T-17 | Index passages checked and fenced (S-14) | Code, tested |
| T-18 | Loopback plus session, Credential Manager (DPAPI) | Code, tested; account and ACL missing (F-01) |
| T-19 | Hash chain and `audit verify` | Code, tested; head export not built (F-04) |
| T-20 | Device revocation, passkey per device | Code, tested |
| T-21 | Resource guard (`llm/guard.py`), index and note caps, tray log cap | Code, tested; log cap added (F-02) |
| T-22 to T-41 | Every test file cited as evidence exists, and the suites pass | Tested |

## Scans run on the owner's PC

| Scan | Command (as in CI) | Result |
|---|---|---|
| Python vulnerabilities | `uv export --frozen --no-emit-project --all-groups` then `pip-audit --strict` (111 packages) | No known vulnerabilities |
| npm vulnerabilities | `npm audit` | 1 low (F-06), fixed; then 0 |
| PHP vulnerabilities, PHPStan, PHPUnit | `docker compose -f services/relay/compose.test.yaml run --rm --build test` | No advisories; PHPStan level 9 no errors; 93 tests OK |
| Secrets | Gitleaks v8.30.1 over all branches, 117 commits | No leaks |
| Runtime tests | `uv run pytest` | 2045 passed, 28 skipped (symlink tests need a privilege this PC's account lacks; CI's Windows job runs them) |

## Licences

What ships with Syrion, from the locked files:

- **Python runtime, 81 packages:** mostly MIT, BSD and Apache-2.0. `certifi`, `orjson` and
  `tqdm` include MPL-2.0, which applies only to their own files and needs nothing from Syrion.
  `piper-tts` is GPL-3.0-or-later, already recorded in ADR-0051: fine for a personal install that
  is not distributed; distributing Syrion would need GPL terms or another speech engine.
- **Dashboard:** the dashboard ships as static files. The LGPL `sharp`/`libvips` packages come
  from Next.js image tooling and are not part of the static files.
- **Relay:** one MIT package.

The CI's SPDX SBOM (anchore/sbom-action) remains the full inventory.
