# ADR-0016: Tray icon and Ctrl+Alt+Shift+S hotkey on plain Win32, with no new dependency

**Status:** Accepted · **Date:** 2026-11-29

## Context
SECURITY §9 lists a system-tray action and a global hotkey as emergency stop triggers. ADR-0015
built the stop and its command-line and dashboard triggers. A stop control on the PC has to work
when the dashboard isn't open and when the runtime's web server is hung.

The usual Python tray library, pystray, has had no release since September 2023. It is LGPL and
also pulls in Pillow and six. A tray icon, a menu and a hotkey are a handful of standard Win32
calls, and the runtime already calls Win32 through `ctypes` for the file tools (ADR-0014).

## Decision
- **No new dependency.** `syrion_runtime.desktop.tray` calls `Shell_NotifyIconW`,
  `RegisterHotKey`, `SetTimer` and the menu functions through `ctypes`, with every argument and
  return type declared. One hidden top-level window owns the icon, the hotkey and the timer, and
  everything runs on its message loop's thread.
- **Its own process.** `syrion tray` (with a console) and `syrion-tray` (a GUI launcher with no
  console, logging to `tray.log` in the data folder) run apart from the runtime. They write the
  stop straight into the database through `EmergencyStops`, like `syrion stop`. A named mutex
  (`Local\SyrionTray`) allows one tray for each Windows session.
- **Stop only.** The menu has the state, Emergency stop, Open dashboard and Quit tray. There is no
  resume: that still needs a passkey in the dashboard. The audit log records the source as `tray`
  or `hotkey`.
- **The hotkey is Ctrl+Alt+Shift+S,** registered with `MOD_NOREPEAT` so holding it down sends one
  stop. If another program already owns it, the tray logs that, shows a notification and keeps
  running with the menu only. It never picks a different key by itself.
- **It shows the state.** Every 2 seconds the tray re-reads the stop. The icon changes to the
  Windows error icon while a stop is on, and a notification announces a stop or resume made
  anywhere else. If the database can't be read, the tray keeps the last known state and says so.
- **Failures are loud.** A stop that can't be written shows "STOP FAILED: run `syrion stop`", with
  the error icon. No exception from a handler ever unwinds into Windows. If Explorer restarts, the
  tray adds its icon again (`TaskbarCreated`).
- **Starting at logon is manual for now.** A shortcut to `.venv\Scripts\syrion-tray.exe` in the
  Startup folder (`shell:startup`). The service account work in Phase 2d-3 may change this.

## Consequences
- More code to keep than a library call, but nothing new in the supply chain. Windows CI drives the
  real message loop: a hotkey message, the timer, the single-instance mutex and quitting.
- The icons are the stock Windows application and error icons until Syrion has its own.
- Any program running as the owner can engage the stop: send the hotkey, or write the database.
  That only takes authority away. Resuming still needs a passkey.
- The tray is Windows only. On other platforms `syrion tray` says so and exits 2.
