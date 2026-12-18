# ADR-0057: Macro settings: websites, documents, folders and the browser

**Status:** Accepted · **Date:** 2026-12-17 · **Amends:** ADR-0056 · **Builds on:** ADR-0033, ADR-0039

## Context
Adding apps with `syrion apps add` in a terminal (ADR-0056) was slow for the owner, who wanted
to manage the list in the dashboard. They also wanted "open YouTube" to open a website, in
Chrome rather than the default browser, and to open their own files and folders the same way.

## Decision
1. **Macro settings, its own tab on the PC's dashboard** (`/macros/`, kept out of Settings so
   that page stays short). Lists the apps and websites, each with Remove;
   searches the Start menu's shortcuts (uninstallers left out) with Add; takes a pasted `.exe`
   or `.lnk` path with a name; takes a website's name and address; and picks the browser
   websites open in. Routes under `/api/apps` need a dashboard session and every POST the
   same-origin checks. The relay forwards none of them, so a phone can't change the list.
2. **Adding needs a passkey**, as for Chat search switches and Websites (ADR-0033, ADR-0039).
   `add/options` checks the entry, then returns a WebAuthn prompt over
   `sha256(canonical({type: "syrion.apps.add", version: 1, name, kind, target, nonce}))`. The
   nonce is kept on the PC for 5 minutes and works once; `add` re-checks the entry and verifies
   the assertion against that exact hash, so an answer can't add a different name or target.
   Refused during an emergency stop. Audited `apps.added` with actor `passkey:<id>`. Removing
   and choosing the browser need only the session: one takes permission away, the other picks
   among browsers already installed. The CLI keeps working, as the owner at the PC.
3. **Websites.** An entry has a kind, `app` or `site`, in one namespace of names. A site's
   address must be `http` or `https` with a host and no user name or password, spaces,
   backslashes or control characters, at most 2048 characters; `youtube.com` is stored as
   `https://youtube.com`. It is checked again before opening. `syrion apps add-site NAME URL`
   adds one at the PC.
4. **The browser.** `default` (Windows' choice, `os.startfile(url)`), or Chrome, Edge or
   Firefox when installed, found through the registry's App Paths. A chosen browser opens with
   `subprocess.Popen([browser.exe, url])`: no shell, and the address always begins with
   `http`, so it can't be read as a browser switch. If the chosen browser is uninstalled, the
   site isn't opened and Syrion says so. Audited `apps.browser_set`. `syrion apps browser`
   shows or sets it.
5. **Shortcut fingerprint.** A `.lnk` is pinned by its SHA-256 when added. If the shortcut later
   points elsewhere, it is refused with `changed` ("add it again"). `.exe` files aren't pinned,
   since every update would break the pin; their path is still re-checked.
6. **Documents and folders.** Kind `file` takes a path to a document or a folder; a folder is
   stored as kind `folder`. Both open with `os.startfile`: a document in the program Windows
   uses for its type, a folder in File Explorer. Only document types are accepted, by an
   allowlist of extensions (PDF, text, Markdown, CSV, Office and OpenDocument files, pictures,
   audio and video), checked on both the path given and the file it resolves to. Never a type
   Windows can run as code (`.exe`, `.bat`, `.cmd`, `.ps1`, `.vbs`, `.js`, `.hta`, `.msi`,
   `.scr`, `.reg`, `.url`, ...), a macro-enabled Office file (`.docm`, `.xlsm`, `.pptm`), or
   `.html` and `.svg`, which can carry script. Network paths (`\\server\share`) and alternate
   data streams are refused. Documents aren't pinned by hash, since saving changes them; the
   path and its type are checked again before opening, and an entry that is now a different
   kind (a file replaced by a folder) is not opened. `syrion apps add-file NAME PATH` adds one
   at the PC.
7. **Persona.** The model is told apps, websites, documents and folders open when the owner
   says "open" and the name, and still can't open them itself.

"my" and "the" before a name are tried as part of it first, so "open my git projects" opens an
entry called "My git projects", and otherwise "git projects".

Entries stored before this ADR (`{name, path}`) still open as apps.

## Consequences
- The list can now be changed from the dashboard, but only on the PC and only with a passkey
  for each addition, so a stolen session alone can't add a program.
- ADR-0056 said opening apps can't open files; listed documents and folders now can, by the
  rules in 6. A document's own content (a macro, a link inside a PDF) is then up to the program
  that opens it, as when the owner double-clicks it.
- Opening a website hands an address to a browser. The browser's own protections apply; Syrion
  only ever opens addresses the owner added.
- The Start menu is read to list shortcut names and paths for the PC's own dashboard; nothing is
  stored until the owner adds one.

## Alternatives rejected
- **A whole folder of allowed programs:** anything dropped into it would become openable.
- **Any file named in Chat, or a whole folder of openable files:** injected text could open
  anything, and a file dropped in would become openable.
- **Any URL spoken in Chat:** injected or misheard text could open any page. Only listed sites
  open.
- **Passing the URL through `cmd /c start`:** a shell parses the address.
