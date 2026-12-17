# ADR-0056: Opening listed apps from Chat

**Status:** Accepted · **Date:** 2026-12-17 · **Builds on:** ADR-0020, ADR-0033, ADR-0051, ADR-0053

## Context
The owner asked Syrion to open apps on the PC: "open VS Code" typed in Chat or said in
Hands-free. They chose that an app they listed themselves opens at once, with no approval card:
the list is the approval. That is a standing permission, which SECURITY §1 principle 3 forbids
except for Chat search's read-only switches (ADR-0033), so it needs its own narrow exception.

## Decision
1. **The owner's list, kept at the PC.** `syrion apps add NAME PATH`, `syrion apps list`,
   `syrion apps remove NAME`. No dashboard page, agent, model or relay message can change it.
   PATH must be an absolute path to an existing `.exe` or `.lnk` (a Start menu shortcut); it is
   stored resolved. Names are 1 to 40 letters, digits, spaces and `.+&'_-`; at most 50 apps.
   Names match however they are written or spoken: "VS Code", "vscode" and "V.S. Code" are the
   same app. Kept in `runtime_meta` under `apps`, so no migration. `syrion apps find TEXT`
   prints ready-made `add` lines for matching Start menu shortcuts.
2. **Only the owner's own message, in a fixed form.** Before any model or search sees it, the
   message is matched against one pattern: an optional greeting and "Syrion,", "please" or
   "can you", then open, launch, start or run, then at most four words (with an optional "the",
   "my", "up", "app", "for me", "please" and punctuation), on one line of at most 120 characters.
   A message with an attachment never matches. Model output, notes, search passages and
   attachments are never parsed, so injected text can't open anything.
3. **What happens.** A listed app opens at once with `os.startfile` on its stored path: no
   shell, no arguments, the path checked again just before. Syrion answers "Opening VS Code."
   through the normal chat frames (model `syrion`, no retrieval), so the dashboard needs no
   change and Hands-free reads it aloud. An unlisted name with "open" or "launch" is answered
   with how to add it; with "start" or "run" it goes to the model as usual ("run the tests").
4. **Refused** from the phone (the relay chat) and while the emergency stop is on, each with a
   plain answer. A program that moved since it was added is not opened.
5. **Audited:** `apps.added`, `apps.removed`, `apps.opened` and `apps.refused` with a code
   (remote, stopped, not_listed, not_found, failed). Data holds the app's name only, never the
   message.
6. **Persona.** The model is told apps open when the owner says "open" and a name, and that it
   can't open them itself, so it never claims one is open.

## Consequences
- A second narrow exception to "no standing permissions", recorded in SECURITY §1 and §2. It
  launches programs the owner chose, nothing else: it can't pass arguments, open files or URLs,
  or run commands.
- Someone with the owner's dashboard session at the PC can open listed apps without a passkey.
  That is what the owner chose; the list holds only apps they would open themselves.
- If the runtime moves to the separate `syrion-runtime` account (F-01), apps open in that
  account's session, not on the owner's desktop. Revisit then.

## Alternatives rejected
- **An approval card for each open:** the owner chose speed; the list is decided at the PC.
- **Letting the model choose a tool:** model output can be steered by injected text.
- **Any program by name, or arbitrary paths:** a general launcher is a general shell.
