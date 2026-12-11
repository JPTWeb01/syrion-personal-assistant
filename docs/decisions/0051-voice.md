# ADR-0051: Voice on the PC: push-to-talk into the message box, replies read aloud on request

**Status:** Accepted · **Date:** 2026-12-05 · **Builds on:** ARCHITECTURE §10, ADR-0020, ADR-0026

## Context
Phase 9 adds voice: talk to Chat instead of typing, and hear replies. A transcript can be misheard
or carry words someone else spoke near the microphone (T-22), so it must never act by itself.
Audio is personal data, so none should be kept. The PC is a Ryzen 7 3700X with an RTX 2070 SUPER
whose 8 GB are mostly taken by Ollama's models, and the owner chose English only and speech to
text on the processor. The owner wants both speaking and listening, each switchable in Settings.

## Decision
1. **Local only.** Speech to text is faster-whisper 1.2.1 (CTranslate2, int8 on the CPU, up to
   8 threads) with its bundled Silero VAD skipping silence; spoken replies are Piper 1.9.0
   (`en_US-ljspeech-high` since the amendment below). Nothing is sent to any cloud. Measured on this PC: a 5 s clip takes
   about 0.7 s with `base.en` (the default) and about 2.4 s with `small.en`
   (`SYRION_VOICE_MODEL=small.en`); a sentence of speech takes 0.3–1 s; the first use loads the
   model in about 2 s. The GPU stays with Ollama.
2. **Models arrive only through `syrion voice setup`.** It downloads from Hugging Face at a pinned
   commit, without a token, into a staging folder; every file's SHA-256 must match the pin before
   the set is moved into `<data dir>/models/voice/`, and the staging folder is always removed. The
   runtime never downloads. Hashes are checked again when a model is loaded, so a changed file is
   refused (`voice_changed`) rather than run. `syrion voice status` says what is installed.
3. **No audio is kept.** The browser records only between the owner's press and Stop (or the
   60 s limit), turns it into 16 kHz mono 16-bit WAV itself and releases the microphone at once.
   The runtime reads that WAV with the standard library in memory: no file, no decoder (so no
   FFmpeg parsing of what the browser sends), no temporary folder. It logs only lengths and
   times, never words or audio. A spoken reply is built in memory and sent with
   `cache-control: no-store`.
4. **Two routes on the local API, never through the relay.** `POST /api/voice/transcribe` (an
   `audio/wav` body of at most 60 s, 0.3 s at least, size checked from the header and while
   streaming) and `POST /api/voice/speak` (JSON text of 1–1,000 characters). Both need the session
   and the runtime's own Origin, are refused under the emergency stop and handle one request at a
   time each (`busy`, 429). `GET /api/voice` says what is ready. The relay has no voice message.
5. **The transcript goes into the message box, never straight to the model (T-22).** It is
   cleaned of control and format characters and capped at 4,000 characters, added to whatever is
   typed, and focused for the owner to check, edit and press Send. From there it is an ordinary
   typed message: the same router, the same cloud cards, the same gateway. Voice is never an
   authentication factor; approvals still need the passkey.
6. **Settings → Voice, kept in the browser like the theme.** "Talk with the mic" (on by default)
   shows the Talk button in Chat. "Spoken replies" is Off, a Read aloud button on each reply (the
   default), or Speak after I use voice (a reply to a message sent from the mic is read by itself;
   the button stays). Neither needs a passkey: listening only fills the box, and speaking only
   reads what is already on screen.
   **Devices (added after Phase 9).** A Devices button in Chat, and the same lists in Settings →
   Voice, choose the microphone Talk records from and the speaker replies play on ("Windows
   default" first; Windows' own default is not changed). The choice is a device name and the
   browser's per-site id, kept in this browser; it is matched by id, then by name, because the
   browser can give a device a new id. A chosen device that is not connected falls back to the
   Windows default and the owner is told. "Test the microphone" shows a live level from the chosen
   microphone; nothing is recorded or sent. The speaker uses `AudioContext.setSinkId` (Chrome and
   Edge); where it is missing, only the microphone list is shown. Nothing new reaches the runtime
   and the headers are unchanged.
7. **Controls.** Talk: click to start and click Stop, or hold and let go; Esc throws the
   recording away. While recording, a red dot and "Recording 0:05 / 1:00" are shown with
   `role=status`, only once sound is arriving from the microphone, so nothing said after it
   appears is lost; Stop waits for the recorder's last samples. Replies are read without Markdown, links and code blocks, in pieces of at most
   600 characters (6,000 in all); "Stop speaking" shows whenever anything plays, and recording or
   sending stops playback.
8. **Headers.** `Permissions-Policy` allows the microphone for the dashboard's own origin only
   (`microphone=(self)`). The recorder is an AudioWorklet served from the dashboard's own files, so
   the page CSP is unchanged.
9. **In the runtime's process.** Transcription and speech run in a worker thread, one at a time
   each, rather than in a separate process: the inputs are bounded WAV and short text, and the
   only parser of untrusted bytes is the standard library's `wave`.

## Consequences
- `faster-whisper` brings CTranslate2, onnxruntime, tokenizers and `av`; `piper-tts` brings
  onnxruntime and espeak-ng data. `av` is installed but never given the browser's audio.
- **piper-tts is GPL-3.0-or-later** (it embeds espeak-ng). Syrion is private and not distributed,
  so this is fine; distributing Syrion would need GPL terms or another speech engine.
- The first download is about 260 MB (`base.en` 145 MB, the voice 114 MB); `small.en` adds about
  485 MB.
- Voice works only on the PC's own dashboard. Voice through the relay would need audio sealed for
  the PC and is not built.
- Chromium's fake microphone tests recording in CI; the words themselves are only tested with the
  real models on the PC.

## Amendment (2026-12-06): the LJ voice and the voice orb
- **Voice.** The owner chose `en_US-ljspeech-high` (a North American female voice, high quality)
  from a preview of eleven Piper voices, asking for one that is free for any use. It is trained on
  Keith Ito's LJ Speech dataset, which is public domain. Amy was not chosen because her licence
  could not be confirmed, and no Canadian Piper voice exists. It is pinned like the old voice
  (commit `b9110752e0ab85cfcf6fc4606b9a08df4c5c1c25` of `rhasspy/piper-voices`, SHA-256 of both
  files) and unmodified.
- **Speaking style.** Replies are read a little slower (length scale × 1.06), with a little more
  rhythm variation (noise width × 1.25, at most 1.0) and a 0.22 s pause between sentences, so they
  sound less robotic. Measured on this PC: a 5.5 s reply is made in about 2.2 s, including loading
  the model the first time.
- **Old voice removed.** `syrion voice setup` deletes `piper-en_US-lessac-medium` only after the
  new voice is installed and verified, so a failed download never leaves the PC without a voice.
  Until the owner runs it, Settings shows spoken replies as "Not set up".
- **Voice orb.** Chat shows a gold orb above the messages while voice is on: it turns slowly when
  waiting, turns light blue while the mic records, spins faster while Syrion transcribes or
  replies, and swells with the voice while a reply is read aloud. It follows the sound through a
  Web Audio `AnalyserNode` placed between the reply and the speaker, which reads levels only and
  records nothing. Phoneme timings were tried in the preview but need a patched model (a new
  `onnx` dependency and a changed SHA-256), so they were left out. The orb is drawn on a canvas
  with no network use, is labelled for screen readers by state, stays still under reduced motion,
  and can be switched off in Settings → Voice ("Voice orb in Chat", kept in this browser).

## Amendment (2026-12-07): Hands-free, with the wake word "Syrion"
The owner asked to talk to Syrion like a smart speaker, keeping Talk and Send as they are.
- **What it does.** A **Hands-free** button next to Talk in Chat. While it is on, saying "Syrion"
  and then a message sends the message once the owner has been quiet for the pause chosen in
  Settings → Voice (1, 1.5, 2 or 3 s; 2 s by default, kept in this browser). "Syrion" alone plays
  a short chime (since ADR-0053, a spoken greeting when replies are on) and listens for 8 s.
  After a reply (and its reading aloud), a follow-up needs no wake word for 8 s. Replies to
  Hands-free are read aloud unless spoken replies are off. Talk is unchanged: its words still go
  into the box to check, and it waits while Hands-free is on.
- **Why sending by itself is acceptable here.** A sent message can only get a reply. Every tool
  use (R0–R2) and every cloud request still needs its own approval card and the passkey, exactly
  as for typed text; nothing about the router, agents, gateway or cards changes. If the message
  box already holds text, nothing is sent: the words are added to the box with a notice.
  Amended 2026-12-08, at the owner's request ("like talking to Siri"): a spoken message is sent by
  itself even when the box holds text, and the typed text stays in the box, unsent. Only a message
  that can't go (an attachment that doesn't fit, a cloud model that needs the "nothing private"
  tick) or arrives while Syrion is still replying is added to the box instead.
  A message that can't go to the chosen model (an attachment, or a training cloud model) is put in
  the box rather than lost.
- **The microphone.** It is open only while Hands-free is on, on the Chat page of this PC's
  dashboard, and closed when the owner turns it off or leaves the page. A status line under the
  button always says what it is doing. The browser tells speech from silence by loudness (an
  adaptive noise floor; a steady sound longer than 20 s counts as noise). Only speech goes to the
  runtime: the first 3 s of each bit, to look for the wake word, and the whole message once it
  was heard. Nothing else leaves the page, and the runtime still keeps no audio and logs no words.
  It does not listen while Syrion replies, speaks or waits for an approval.
- **The wake word.** It is found in the existing `base.en` transcript, at the start only, by a
  phonetic pattern (Whisper writes "Syrion" as "Syrian", "Siri", "Si Rionne" and similar; giving
  Whisper the word as a prompt or hotword made it drop the word, so that was not used). The owner
  accepted that "Siri" or "Syrian" at the start of a sentence can wake it. Whole phrases the pattern
  can't cover are listed too: through the owner's headset Whisper wrote "See you again" every time
  (2026-12-08), so a sentence starting with it wakes Syrion as well; "See you" and "See you
  tomorrow" do not. openWakeWord's models
  (CC BY-NC-SA) and Porcupine (needs an account key) were rejected for their licences. No runtime
  change and no new dependency.
