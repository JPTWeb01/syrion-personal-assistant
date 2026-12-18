# ADR-0058: Wake Syrion by voice, with the dashboard closed

**Status:** Accepted · **Date:** 2026-12-17 · **Builds on:** ADR-0051 (Hands-free amendment), ADR-0053, ADR-0057

## Context
Hands-free (ADR-0051) hears "Syrion" only while the Chat page is open with Hands-free on; the
microphone closes when the owner leaves the page. The owner wanted to say "Syrion" with the
dashboard closed and have Syrion open, like a smart speaker. Something on the PC must keep
listening while no page is open, and that is the runtime.

## Decision
1. **A switch, off by default.** "Wake Syrion by voice" in Settings → Voice. Turning it on needs
   one of this PC's passkeys over a challenge naming a one-time number (each prompt works once, for
   5 minutes), and is refused during an emergency stop; turning it off needs only the session and
   works at once. At the PC, `syrion voice wake on|off|status` does the same. The choice is kept in
   `runtime_meta` (`voice.wake`), and each change is audited (`voice.wake_on`, `voice.wake_off`).
   The routes are under `/api/voice/wake`; the relay forwards none of them.
2. **The runtime listens, with what it already has.** A thread opens Windows' default microphone
   through winmm's `waveIn` with `ctypes` (16 kHz mono 16-bit; no new dependency, like the tray in
   ADR-0016) and tells speech from silence by loudness with a port of the dashboard's
   `SpeechGate`. Only the first 3 s of each bit of speech (with 0.3 s from just before it) go to the
   `base.en` model Talk already uses, in memory, and only to look for the name at the start with a
   port of the dashboard's `wakeWord` (both ports are tested with the dashboard's own cases).
   Nothing is kept or logged but lengths and timing.
3. **What "Syrion" does.** Chat on this PC's dashboard opens in its own window: Chrome's app window
   (`--app=`, no tabs or address bar), else Edge's, else the default browser. The page starts
   Hands-free as if it had heard the name itself: the greeting (ADR-0053), then 8 s to say the
   message. Words said in the same breath as the name are not kept; the owner says the message
   after the greeting. A Chat page already open on this PC asks the runtime every 2 s and gets the
   wake instead, so a second window doesn't open.
4. **When it is quiet.** During an emergency stop; while a Chat page has Hands-free on (that page
   has the microphone, and reports it in its 2 s question); while Syrion replies; for 8 s after
   each wake, which also closes the microphone so the new page can take it; and when the model,
   the microphone or Windows is missing (the switch then shows "unavailable"). A microphone that
   fails is tried again after 5 s, then up to a minute apart.
5. **The browser and sound.** A window the runtime opens had no click, and Chrome may keep its
   sound off until there is one. The page then says "Click Hands-free to start listening" instead
   of listening to nothing. Chrome's flag to lift that rule was not used: it would apply to every
   site for the rest of that browser's session.

## Consequences
- With the switch on, Windows shows the microphone in use whenever the runtime listens, and the
  runtime turns every bit of speech near the PC into text in memory to look for the name. This is
  the cost the owner chose; it is off by default and one click turns it off.
- False wakes: as in Hands-free, "Siri" or "Syrian" at the start of a sentence can wake it. The
  worst result is that Chat's window opens, or an open Chat page starts listening.
- The wake word can't send a message, use a tool or approve anything: it only opens Chat and starts
  Hands-free, whose messages get replies and whose tool use still needs a card and a passkey.
- The runtime uses Windows' default microphone, not the one chosen in Chat's Devices, which the
  browser keeps to itself.
- The runtime must be running; Phase 10's installer starts it at sign-in.

## Amendment (2026-12-18): quiet microphones
The browser boosts the microphone (automatic gain control); the runtime reads it raw. On the
owner's webcam microphone a still room measured about 0.0001 and "Syrion" 0.009-0.025, so the
dashboard's speech floor of 0.015 let most wakes pass unheard. The wake listener now treats sound
above 0.003 (or three times the room's noise) as speech, and raises quiet speech to a peak of 0.5,
by at most 20 times, before it is turned into text. Nothing else changes: still only the first
3 s, in memory, only for the name. A louder room only means more speech is checked and dropped.
