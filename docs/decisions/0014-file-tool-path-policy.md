# ADR-0014: File tools read through checked handles, inside roots the owner adds at the PC

**Status:** Accepted · **Date:** 2026-11-29

## Context
Phase 2d adds the first real tools, `files.read` and `files.list`. An agent chooses the target path,
and an agent can be steered by text it has read (S-10), so the path has to be treated as hostile.
On Windows a path can escape a folder in many ways: `..`, junctions, symlinks, hard links, 8.3 short
names, alternate data streams, device names, UNC and `\\?\` prefixes, and names that end in a dot
or space and are silently trimmed. A check made on the path string can also be invalidated before
the file is opened (time of check to time of use), for example by swapping a folder for a junction
between approval and execution.

## Decision
- **Roots are chosen at the PC.** `syrion roots add PATH [--restricted]`, `roots list` and
  `roots remove ID`. Roots are stored in the database (migration 0005) as canonical real paths, and
  every change writes `root.added` or `root.removed` in the same transaction, with the root id and
  classification but not the path. Triggers refuse deleting a row, changing it, or bringing back a
  removed root. There is no HTTP route or tool that changes roots.
- **Two classifications.** A PRIVATE root may be read inside, one approval per operation. A
  RESTRICTED root may never be read, even with a signed approval (S-14), and is left out of
  listings; it is meant for a folder inside a PRIVATE one. RESTRICTED wins over PRIVATE.
- **What a root cannot be.** A whole drive or `/`; the runtime's data folder, a folder inside it or
  a folder containing it (the database and passkey records are never readable); a PRIVATE folder
  inside a RESTRICTED one; or a duplicate (case-insensitive on Windows).
- **Targets must already be canonical.** The lexical check refuses, without touching the disk: a
  relative or drive-relative path, `/` on Windows, UNC, `\\?\`, `\\.\` and `\??\` prefixes, empty,
  `.` and `..` segments, `<>:"|?*`, control characters, a trailing dot or space, and device names
  (`CON`, `NUL`, `COM1`, `LPT¹` and the rest, with or without an extension). Then the runtime data
  folder, then RESTRICTED roots, then the PRIVATE roots: deny by default.
- **The file system check uses the opened handle.** The target is opened without following a final
  link (`FILE_FLAG_OPEN_REPARSE_POINT`, or `O_NOFOLLOW`), never with delete sharing. Through that
  handle the runtime refuses a link or reparse point, the wrong kind (file or folder), a file with
  more than one hard link, and any handle whose final path differs from the requested path except
  by case. A junction or symlink anywhere in the path, an 8.3 short name or a mount point all
  change the final path and are refused as `moved`. Reading and listing then use the same handle,
  so what was checked is what is read.
- **Checks run twice.** The tool validator runs on the proposal and again on the frozen operation
  after the approval is consumed, so a root removed, a folder marked RESTRICTED or a file swapped
  after approval fails the execution. The approval is marked failed and is never reused.
- **Limits.** `files.read` returns UTF-8 text (a BOM is dropped) of at most 1 MiB with its size and
  SHA-256. `files.list` is one level, at most 500 entries, sorted by name; links are shown as links
  and never followed. Both are R0 and take no parameters, so an approval covers exactly one target.
- **Audit.** `operation.executed` records the result's hash and size; `operation.failed` records the
  reason code. Never the path or the content.

## Consequences
- Files reached through a link, a short name or a second hard link can't be read at all, even when
  the real file is inside a root. The owner adds the real folder as a root instead.
- Folder names that Windows would accept but treats specially (a trailing dot, `aux.md`) can't be
  read. That is rare in a notes vault, and a refusal names the reason.
- Non-text files are refused (`not_text`). Binary tools, if ever needed, are a separate decision.
- The Windows code calls Win32 through `ctypes`; CI now runs the runtime tests on Windows as well as
  Linux, so both file layers are tested.
- Someone who can already write the runtime's database can add a root. The service account and
  file ACLs (Phase 2d-3) are the defence, as for the audit log.
