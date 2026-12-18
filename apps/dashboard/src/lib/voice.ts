"use client";

/**
 * Voice in the browser (ADR-0051): the owner's two Settings choices, push-to-talk recording, and
 * reading replies aloud. Recording runs only between the owner's press and Stop (or the time limit);
 * the microphone is released as soon as it ends. On a paired phone the same voice uses the phone's
 * microphone and speaker and the PC's speech models, through the relay (ADR-0059).
 */

import { useEffect, useState } from "react";

import { ApiError } from "@/lib/errors";
import { currentMode } from "@/lib/mode";
import { RUNTIME_URL } from "@/lib/runtime";
import { downsample, encodeWav, speechChunks, speechText } from "@/lib/voice-audio";
import {
  REMOTE_PIECE_CHARS,
  opusDidNotPlay,
  remoteSpeak,
  remoteTranscribe,
} from "@/lib/voice-remote";
import {
  missingMicMessage,
  missingSpeakerMessage,
  openMicrophone,
  pointAtSpeaker,
} from "@/lib/voice-devices";

// -- the owner's choices, kept in this browser like the theme (no secrets, no passkey needed) ----

export type Replies = "off" | "button" | "after-voice";
/** Hands-free sends this many seconds after the owner stops talking (ADR-0051 amendment). */
export const PAUSES = [1, 1.5, 2, 3] as const;
export type Pause = (typeof PAUSES)[number];
export type VoiceChoices = { mic: boolean; replies: Replies; orb: boolean; pause: Pause };

const MIC_KEY = "syrion-voice-mic";
const REPLIES_KEY = "syrion-voice-replies";
const ORB_KEY = "syrion-voice-orb";
const PAUSE_KEY = "syrion-voice-pause";
const CHANGED = "syrion-voice-changed";
export const DEFAULT_CHOICES: VoiceChoices = { mic: true, replies: "button", orb: true, pause: 2 };

export function readChoices(): VoiceChoices {
  const replies = window.localStorage.getItem(REPLIES_KEY);
  const pause = Number(window.localStorage.getItem(PAUSE_KEY));
  return {
    mic: window.localStorage.getItem(MIC_KEY) !== "off",
    replies: replies === "off" || replies === "after-voice" ? replies : "button",
    orb: window.localStorage.getItem(ORB_KEY) !== "off",
    pause: PAUSES.find((p) => p === pause) ?? DEFAULT_CHOICES.pause,
  };
}

export function saveChoices(choices: VoiceChoices) {
  if (choices.mic) window.localStorage.removeItem(MIC_KEY);
  else window.localStorage.setItem(MIC_KEY, "off");
  if (choices.replies === "button") window.localStorage.removeItem(REPLIES_KEY);
  else window.localStorage.setItem(REPLIES_KEY, choices.replies);
  if (choices.orb) window.localStorage.removeItem(ORB_KEY);
  else window.localStorage.setItem(ORB_KEY, "off");
  if (choices.pause === DEFAULT_CHOICES.pause) window.localStorage.removeItem(PAUSE_KEY);
  else window.localStorage.setItem(PAUSE_KEY, String(choices.pause));
  window.dispatchEvent(new Event(CHANGED));
}

/** The choices, kept in step with Settings in this tab and in any other. */
export function useVoiceChoices(): VoiceChoices {
  const [choices, setChoices] = useState<VoiceChoices>(DEFAULT_CHOICES);
  useEffect(() => {
    const update = () => setChoices(readChoices());
    update();
    window.addEventListener(CHANGED, update);
    window.addEventListener("storage", update);
    return () => {
      window.removeEventListener(CHANGED, update);
      window.removeEventListener("storage", update);
    };
  }, []);
  return choices;
}

// -- the runtime's two voice routes ------------------------------------------------------------

async function refusal(response: Response): Promise<ApiError> {
  const payload: unknown = await response.json().catch(() => null);
  const code =
    payload && typeof payload === "object" && "error" in payload
      ? String((payload as { error: unknown }).error)
      : `http_${response.status}`;
  return new ApiError(response.status, code);
}

export async function transcribe(wav: ArrayBuffer): Promise<{ text: string; seconds: number }> {
  if (currentMode() === "remote") return remoteTranscribe(wav);
  const response = await fetch(`${RUNTIME_URL}/api/voice/transcribe`, {
    method: "POST",
    cache: "no-store",
    credentials: "include",
    headers: { "content-type": "audio/wav" },
    body: wav,
  });
  if (!response.ok) throw await refusal(response);
  return (await response.json()) as { text: string; seconds: number };
}

async function speakPiece(text: string): Promise<ArrayBuffer> {
  if (currentMode() === "remote") return remoteSpeak(text);
  const response = await fetch(`${RUNTIME_URL}/api/voice/speak`, {
    method: "POST",
    cache: "no-store",
    credentials: "include",
    headers: { "content-type": "application/json" },
    body: JSON.stringify({ text }),
  });
  if (!response.ok) throw await refusal(response);
  return response.arrayBuffer();
}

/** A sentence for the owner, never the raw code. */
export const VOICE_MESSAGES: Record<string, string> = {
  voice_not_installed: "Voice isn't set up on this PC yet. See Settings → Voice.",
  voice_changed:
    "A voice model file changed on disk, so Syrion refused it. Run `uv run syrion voice setup` again.",
  busy: "Syrion is still busy with the last voice request. Try again in a moment.",
  stopped: "The emergency stop is on. Resume first.",
  audio_too_short: "That was too short to hear. Hold the mic button while you speak.",
  audio_too_long: "Recordings can be at most one minute.",
  audio_format: "The recording couldn't be read. Try again.",
  text_too_long: "That reply is too long to read in one piece.",
  unauthenticated: "Your session ended. Sign in again.",
  pc_offline: "Your PC didn't answer. Is Syrion running on it?",
  unavailable: "Voice isn't available from your PC. Update and restart Syrion there.",
  unknown_type: "Your PC's Syrion is older than this page. Update and restart Syrion there.",
  gone: "Part of the spoken reply was lost on the way. Press Read aloud again.",
};

export function describeVoiceError(error: unknown): string {
  if (error instanceof ApiError)
    return VOICE_MESSAGES[error.code] ?? `The runtime refused (${error.code}).`;
  if (error instanceof Error && error.name === "NeedsClick")
    return "Click Hands-free to start listening. The browser waits for a click before a page it opened by itself may use sound.";
  if (error instanceof DOMException) {
    if (error.name === "NotAllowedError" || error.name === "SecurityError")
      return "The browser blocked the microphone. Allow it for this site (the icon at the left of the address bar), then try again.";
    if (error.name === "NotFoundError" || error.name === "OverconstrainedError")
      return "No microphone was found. Plug one in, then try again.";
    if (error.name === "NotReadableError")
      return "Another app is using the microphone. Close it, then try again.";
  }
  return "Can't reach the runtime. Is it running?";
}

// -- one shared audio context, created on a click so the browser lets it play ---------------------

let shared: AudioContext | null = null;
let analyser: AnalyserNode | null = null;

/** Call from a click or key press: browsers only allow sound after the owner has interacted. */
export function audioContext(): AudioContext {
  if (shared === null || shared.state === "closed") shared = new AudioContext();
  if (shared.state === "suspended") void shared.resume();
  return shared;
}

/**
 * Where spoken replies go on their way to the speaker: it measures the sound so the voice orb can
 * move with it. It reads levels only; nothing is recorded or kept.
 */
function speechOutput(context: AudioContext): AnalyserNode {
  if (analyser === null || analyser.context !== context) {
    analyser = context.createAnalyser();
    analyser.fftSize = 1024;
    analyser.smoothingTimeConstant = 0.6;
    analyser.connect(context.destination);
  }
  return analyser;
}

/** The analyser of the voice that is playing, if any has played; for the voice orb. */
export function speechAnalyser(): AnalyserNode | null {
  return analyser !== null && analyser.context === shared ? analyser : null;
}

// -- push-to-talk ------------------------------------------------------------------------------

/** One recording: the microphone is on from `start` until `finish` or `cancel`. */
export class Recording {
  private constructor(
    private readonly stream: MediaStream,
    private readonly context: AudioContext,
    private readonly node: AudioWorkletNode,
    private readonly blocks: Float32Array[],
    /** Set when the chosen microphone was not connected and the Windows default was used. */
    readonly notice: string | null,
  ) {}

  static async start(): Promise<Recording> {
    // The microphone chosen in Chat or Settings, or the Windows default.
    const { stream, missing } = await openMicrophone();
    const notice = missing === null ? null : missingMicMessage(missing);
    // Its own context, closed when the recording ends, so nothing keeps the microphone open.
    const context = new AudioContext();
    try {
      await context.audioWorklet.addModule("/voice-capture.js");
      const source = context.createMediaStreamSource(stream);
      const node = new AudioWorkletNode(context, "voice-capture", {
        numberOfInputs: 1,
        numberOfOutputs: 0,
        channelCount: 1,
        channelCountMode: "explicit",
      });
      const blocks: Float32Array[] = [];
      // Resolve once sound is arriving (or after a second, rather than hang), so nothing the
      // owner says after "Recording" appears is lost.
      await new Promise<void>((resolve) => {
        const timer = setTimeout(resolve, 1000);
        node.port.onmessage = (
          event: MessageEvent<Float32Array | { last: Float32Array } | string>,
        ) => {
          if (event.data instanceof Float32Array) blocks.push(event.data);
          else if (event.data === "started") {
            clearTimeout(timer);
            resolve();
          }
        };
        source.connect(node);
      });
      return new Recording(stream, context, node, blocks, notice);
    } catch (error) {
      for (const track of stream.getTracks()) track.stop();
      void context.close();
      throw error;
    }
  }

  /** Ends the recording and returns it as 16 kHz WAV. */
  async finish(): Promise<ArrayBuffer> {
    // Ask the worklet for its last partial block and wait for it (a busy PC can take a while),
    // giving up after a second rather than hanging.
    await new Promise<void>((resolve) => {
      const timer = setTimeout(resolve, 1000);
      this.node.port.onmessage = (
        event: MessageEvent<Float32Array | { last: Float32Array } | string>,
      ) => {
        if (event.data instanceof Float32Array) {
          this.blocks.push(event.data);
          return;
        }
        if (typeof event.data === "string") return;
        this.blocks.push(event.data.last);
        clearTimeout(timer);
        resolve();
      };
      this.node.port.postMessage("flush");
    });
    const rate = this.context.sampleRate;
    this.release();
    const length = this.blocks.reduce((sum, block) => sum + block.length, 0);
    const all = new Float32Array(length);
    let at = 0;
    for (const block of this.blocks) {
      all.set(block, at);
      at += block.length;
    }
    this.blocks.length = 0;
    return encodeWav(downsample(all, rate));
  }

  /** Ends the recording and throws it away. */
  cancel() {
    this.release();
    this.blocks.length = 0;
  }

  private release() {
    for (const track of this.stream.getTracks()) track.stop();
    this.node.port.onmessage = null;
    this.node.disconnect();
    void this.context.close();
  }
}

// -- reading aloud -----------------------------------------------------------------------------

/** Reads one text aloud in pieces, fetching the next piece while the current one plays. */
export class Reader {
  private source: AudioBufferSourceNode | null = null;
  private stopped = false;

  constructor(
    private readonly onEnd: (error: unknown) => void,
    /** Told when the chosen speaker was not connected and the Windows default was used. */
    private readonly onNotice?: (message: string) => void,
  ) {}

  async read(markdown: string) {
    // Through the relay, smaller pieces: each comes back in about one sealed message.
    const remote = currentMode() === "remote";
    const { chunks } = speechChunks(speechText(markdown), remote ? REMOTE_PIECE_CHARS : undefined);
    const context = audioContext();
    try {
      const missing = await pointAtSpeaker(context);
      if (this.stopped) return;
      if (missing !== null) this.onNotice?.(missingSpeakerMessage(missing));
      let next = chunks.length > 0 ? speakPiece(chunks[0] ?? "") : null;
      for (let i = 0; i < chunks.length && next; i++) {
        const wav = await next;
        if (this.stopped) return;
        next = i + 1 < chunks.length ? speakPiece(chunks[i + 1] ?? "") : null;
        const audio = await context.decodeAudioData(wav).catch(async (error: unknown) => {
          // A browser that claims Opus but can't decode it: this piece and the next again, as
          // AAC, one at a time, since the PC's voice answers one request at a time.
          if (!remote || !opusDidNotPlay()) throw error;
          await next?.catch(() => null);
          const again = await speakPiece(chunks[i] ?? "");
          next = i + 1 < chunks.length ? speakPiece(chunks[i + 1] ?? "") : null;
          return context.decodeAudioData(again);
        });
        if (this.stopped) return;
        await new Promise<void>((resolve) => {
          const source = context.createBufferSource();
          source.buffer = audio;
          source.connect(speechOutput(context));
          source.onended = () => resolve();
          this.source = source;
          source.start();
        });
        this.source = null;
        if (this.stopped) return;
      }
      this.onEnd(null);
    } catch (error) {
      if (!this.stopped) this.onEnd(error);
    }
  }

  stop() {
    this.stopped = true;
    try {
      this.source?.stop();
    } catch {
      // already ended
    }
    this.source = null;
  }
}
