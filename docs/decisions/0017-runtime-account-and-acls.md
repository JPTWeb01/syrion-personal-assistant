# ADR-0017: The syrion-runtime account and its NTFS permissions, set by a script the owner runs

**Status:** Accepted · **Date:** 2026-11-29

## Context
ADR-0014, ADR-0015 and SECURITY §10 rely on a separate Windows account for the runtime, with file
permissions set so that it can read only the folders the owner allowed. That is the second
enforcement layer behind the gateway's path policy. Until now the runtime ran as the owner, with
its data in `%USERPROFILE%\.syrion`.

Setting this up touches accounts and permissions on the owner's PC. That needs administrator
rights, so the owner runs it, sees what will change first, and can check or undo it later.

## Decision
- **`scripts\windows\Set-SyrionAccess.ps1`, for Windows PowerShell 5.1, with no modules to
  install.** With no switch it changes nothing and prints what `-Apply` would do. `-Apply` needs an
  elevated shell. `-Verify` reports every difference and exits 1 if there is one. `-Remove` revokes
  the grants, and `-DeleteAccount` also deletes the account.
- **The account `syrion-runtime`** is a standard local account. It is not in Administrators (the
  script refuses to continue if it is) and not added to Users. It has a 48-character random
  password that is never shown or stored, and it is hidden from the sign-in screen. Whatever runs
  the runtime as this account later sets the password it needs.
- **The data folder moves to `%ProgramData%\Syrion`.** Inheritance is off. Only SYSTEM and
  Administrators (full control), and the owner and `syrion-runtime` (modify) have access.
  Everything inside only inherits, and `-Verify` checks that. `SYRION_DATA_DIR` is set for the
  machine, so the owner's commands and the runtime use the same folder.
- **The existing database is moved, not copied and forgotten.** With Syrion closed (checked by
  opening the file exclusively), the script copies `syrion.db` and its WAL files, runs `syrion
  audit verify` on the copy, and only then renames the old files to `*.moved`. If the check fails,
  the copy is deleted and nothing moves. If databases exist in both places, it stops and changes
  nothing.
- **The roots come from Syrion itself** (`syrion roots list --json`), so the owner never keeps a
  second list. Each PRIVATE root gets an inheritable read-and-execute allow for
  `syrion-runtime`. Each RESTRICTED root gets an inheritable deny, which Windows applies before any
  allow. Even a bug in the path policy can't make Windows hand over that content.
- **The script remembers its grants** in `HKLM\SOFTWARE\Syrion\Access`, which only administrators
  can change and not in the data folder that the runtime account can write. When a root is
  removed from Syrion, the next `-Apply` revokes its grant, and `-Verify` reports it until then.
- **Not in this step:** running the runtime as `syrion-runtime`. The code and its Python live in
  the owner's profile today, which that account can't read. The installer will place them
  somewhere neutral and register the Task Scheduler task.

## Consequences
- Until the runtime runs as `syrion-runtime`, the new ACLs mainly protect the data folder from
  other local accounts. Restricted content is still protected by the path policy alone.
- The owner keeps write access to the data folder, so malware running as the owner can still
  change the database (THREAT_MODEL T-18). The owner's own commands (`syrion stop`,
  `syrion roots`) need that access.
- Adding or removing a root is now two steps: `syrion roots add|remove`, then `-Apply` as
  administrator. `-Verify` shows when the second step is missing.
- Windows CI runs elevated, so it runs the full cycle with a throwaway account: apply, verify,
  drift, revoke, remove. On other machines that test runs only with `SYRION_ACL_TESTS=1` in an
  elevated shell.
