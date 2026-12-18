# ADR-0059: Voice on a paired phone

**Status:** Accepted · **Date:** 2026-12-18 · **Builds on:** ADR-0026, ADR-0051, ADR-0053

## Context
The owner chose one main PC with the relay (ADR-0026) for using Syrion away from it. Chat works on
a paired phone, but voice (ADR-0051) was PC-only: Talk, Read aloud and Hands-free called the
runtime's `/api/voice/*` routes, which the relay doesn't forward. The owner wanted the same voice on
the phone: the phone's own microphone and speaker, with Syrion answering as it does on the PC.

The speech models (faster-whisper and Piper) are on the PC, and a phone can't run them in a
browser. Everything between the two goes through the relay as sealed messages of at most 32 KiB,
which the PC reads every 2 s while a phone is active.

## Decision
1. **The PC's models, through the relay.** Four sealed request types: `voice.status`,
   `voice.hear`, `voice.speak` and `voice.part`. They run on the PC's `VoiceService`, so its rules
   still apply: one request at a time ("busy"), refused during an emergency stop ("stopped"), and
   "unavailable" when voice isn't set up. A PC whose Syrion predates this answers `unknown_type`,
   and the phone then shows no voice buttons.
2. **Recordings as G.711 mu-law.** The phone records at 16 kHz as on the PC, then sends one byte a
   sample, in parts of 22 KiB (about 1.4 s) under one random clip id, all at once. The PC rebuilds
   16-bit samples with a 256-entry table, the standard's own decoder, so it still runs no audio
   decoder on what a device sends. A part must be valid base64url within its size, and a recording
   is at most 60 s (43 parts) and at least 0.3 s, as on the PC. The PC keeps one unfinished
   recording per phone, in memory, for at most 60 s; a new clip replaces it. The last part's answer
   carries the words.
3. **Replies compressed on the PC.** Piper's WAV is about 44 KB a second, more than a sealed
   message holds. The PC compresses each spoken piece with PyAV, already a dependency through
   faster-whisper: Opus in Ogg at 16 kbps, or AAC in MP4 at 24 kbps for browsers without Opus
   (Safari). This is encoding the PC's own audio; nothing from a phone is decoded this way. A piece
   that doesn't fit one message is sent in 22 KiB parts that the phone fetches with `voice.part`.
   The PC keeps them per phone for 60 s and forgets them once sent.
4. **Smaller pieces on the phone.** Read aloud splits a reply into pieces of at most 150
   characters on the phone (600 on the PC). Each piece then comes back in about one message, and
   the first plays after one round trip (about 3-5 s). While an answer is awaited, the phone reads
   its outbox every second instead of every 2 s.
5. **The same on the page.** Talk, Read aloud, Hands-free with its greeting and short replies
   (ADR-0053), the voice orb, and the phone's own microphone and speaker choices all work as on the
   PC. Settings on the phone shows the Voice card, and its choices are kept in that browser. Waking
   Syrion with the page closed (ADR-0058) stays PC-only: it opens a window on the PC.

## Consequences
- Speech goes from the phone to the PC end-to-end encrypted, like chat. The relay sees only how
  many messages there are and their size, which shows roughly how long each recording and reply is.
- The PC turns a phone's recording into text as it does a local one. Nothing is written to disk or
  logged but lengths and timing.
- Hands-free on the phone sends each bit of speech (at most 3 s) to the PC to look for "Syrion", as
  on the PC. That is more relay traffic than typing: a 3 s check is 3 parts. The relay's limit of
  120 messages a minute per session still leaves room for a 60 s recording (43 parts).
- Replies on the phone start later than on the PC (a round trip of 3-5 s per piece rather than
  under 1 s) and sound slightly worse because of the compression.
- The relay site must be deployed again for phones to get the new page.
