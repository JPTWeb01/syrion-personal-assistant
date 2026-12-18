"use client";

/**
 * Hands-free voice in Chat (ADR-0051 amendment, T-22): say "Syrion", then the message; it is sent
 * after the owner's chosen pause. The microphone is open only while the owner has Hands-free on,
 * on the Chat page of this PC's dashboard, and it is released when they turn it off or leave.
 *
 * Nothing is recorded continuously. The page keeps the last third of a second, so a word isn't
 * clipped, and the speech in progress. Only speech goes to the runtime to be turned into text: the
 * first 3 s of each, to look for the wake word, and the whole message once it was heard. Anything
 * else is thrown away at once, and the runtime keeps no audio and logs no words.
 */

import { SpeechGate, rms, wakeWord } from "@/lib/hands-free-core";
import { audioContext, transcribe } from "@/lib/voice";
import { downsample, encodeWav } from "@/lib/voice-audio";
import { openMicrophone } from "@/lib/voice-devices";

export type HandsFreeState =
  | "starting"
  | "waiting" // for the wake word
  | "follow-up" // for a message without the wake word, for a few seconds
  | "listening" // to the message
  | "transcribing"
  | "paused"; // while Syrion replies, speaks, or waits for an approval

/** Speech kept from before it was loud enough to count, so the first sound isn't lost. */
const PRE_ROLL_SECONDS = 0.35;
/** A pause this long ends a bit of speech while waiting for the wake word. */
const WAKE_GAP_SECONDS = 0.6;
/** Only the first seconds of speech are turned into text to look for the wake word. */
const WAKE_CHECK_SECONDS = 3;
/** The runtime refuses anything shorter. */
const SHORTEST_SECONDS = 0.35;
/** A message is cut off here, like a Talk recording. */
const LONGEST_SECONDS = 60;

type Mode =
  | { kind: "wake"; blocks: Float32Array[] | null; checking: boolean; ignore: boolean }
  | { kind: "window"; until: number } // a follow-up needs no wake word
  | { kind: "message"; blocks: Float32Array[] }
  | { kind: "busy" }; // turning the message into text

export type HandsFreeEvents = {
  onState: (state: HandsFreeState) => void;
  /** The words after the wake word, ready to send. */
  onMessage: (text: string) => void;
  /** The wake word was said alone: Syrion is listening for the message now. */
  onWake: () => void;
  /** Something the owner must know; hands-free has stopped. */
  onError: (error: unknown) => void;
  /** The chosen microphone was missing and the Windows default is used. */
  onNotice: (message: string) => void;
};

/** Codes from the runtime that are only a moment's trouble: the bit of speech is skipped. */
const PASSING = new Set(["busy", "audio_too_short"]);

/** The browser lets the page use sound only after a click (no click opened this window). */
export class NeedsClick extends Error {
  constructor() {
    super("needs_click");
    this.name = "NeedsClick";
  }
}

export class HandsFree {
  private stream: MediaStream | null = null;
  private context: AudioContext | null = null;
  private node: AudioWorkletNode | null = null;
  private gate: SpeechGate | null = null;
  private rate = 48_000;
  private preRoll: Float32Array[] = [];
  private mode: Mode = { kind: "wake", blocks: null, checking: false, ignore: false };
  private paused = false;
  /** A follow-up was asked for (or under way) when Syrion paused: it opens again afterwards. */
  private followUpLater = false;
  private followUpSeconds = 8;
  private stopped = false;
  private state: HandsFreeState = "starting";
  /** Whether the latest block was quiet after speech: the speech in progress has ended. */
  private ended = true;

  constructor(
    private pauseSeconds: number,
    private readonly events: HandsFreeEvents,
  ) {}

  async start(missingMessage: (label: string) => string) {
    this.set("starting");
    // Called from the owner's click, so the browser allows the wake chime to play later.
    audioContext();
    const { stream, missing } = await openMicrophone();
    if (this.stopped) {
      for (const track of stream.getTracks()) track.stop();
      return;
    }
    this.stream = stream;
    if (missing !== null) this.events.onNotice(missingMessage(missing));
    const context = new AudioContext();
    this.context = context;
    try {
      // Opened by the wake word rather than a click, the browser may hold sound back until the
      // owner clicks: then say so, rather than listen to nothing.
      if (context.state === "suspended") {
        await Promise.race([
          context.resume(),
          new Promise((resolve) => window.setTimeout(resolve, 1000)),
        ]);
        if ((context.state as AudioContextState) !== "running") throw new NeedsClick();
      }
      await context.audioWorklet.addModule("/voice-capture.js");
      if (this.stopped) return;
      this.rate = context.sampleRate;
      this.gate = new SpeechGate(4096 / this.rate);
      const node = new AudioWorkletNode(context, "voice-capture", {
        numberOfInputs: 1,
        numberOfOutputs: 0,
        channelCount: 1,
        channelCountMode: "explicit",
      });
      node.port.onmessage = (event: MessageEvent<unknown>) => {
        if (event.data instanceof Float32Array) this.block(event.data);
      };
      context.createMediaStreamSource(stream).connect(node);
      this.node = node;
      this.set(this.paused ? "paused" : "waiting");
    } catch (error) {
      this.stop();
      throw error;
    }
  }

  /** Turns hands-free off and releases the microphone. */
  stop() {
    this.stopped = true;
    this.followUpLater = false;
    for (const track of this.stream?.getTracks() ?? []) track.stop();
    if (this.node) {
      this.node.port.onmessage = null;
      this.node.disconnect();
    }
    void this.context?.close();
    this.stream = null;
    this.node = null;
    this.context = null;
    this.preRoll = [];
    this.mode = { kind: "wake", blocks: null, checking: false, ignore: false };
  }

  setPause(seconds: number) {
    this.pauseSeconds = seconds;
  }

  /** While Syrion replies, reads aloud or waits for an approval, the microphone is not heard. */
  setPaused(paused: boolean) {
    if (paused === this.paused) return;
    this.paused = paused;
    if (paused && this.mode.kind === "window") this.followUpLater = true;
    if (!paused && this.followUpLater && this.mode.kind !== "busy") {
      this.followUpLater = false;
      this.followUp(this.followUpSeconds);
      return;
    }
    if (paused && this.mode.kind !== "busy") {
      this.mode = { kind: "wake", blocks: null, checking: false, ignore: false };
      this.gate?.reset();
    }
    if (this.node && this.mode.kind !== "busy") this.set(paused ? "paused" : "waiting");
  }

  /** Listens for a message without the wake word for a while (after a reply, or "Syrion" alone). */
  followUp(seconds: number) {
    this.followUpSeconds = seconds;
    if (this.paused) {
      this.followUpLater = true;
      return;
    }
    if (this.stopped || this.mode.kind === "busy") return;
    this.gate?.reset();
    this.mode = { kind: "window", until: Date.now() + seconds * 1000 };
    this.set("follow-up");
  }

  private set(state: HandsFreeState) {
    if (state === this.state) return;
    this.state = state;
    this.events.onState(state);
  }

  private seconds(blocks: Float32Array[]) {
    return blocks.reduce((sum, b) => sum + b.length, 0) / this.rate;
  }

  private block(samples: Float32Array) {
    if (this.stopped || !this.gate) return;
    const step = this.gate.push(rms(samples));
    this.ended = !step.speech;
    const preRoll = [...this.preRoll];
    this.preRoll.push(samples);
    while (this.preRoll.length > 1 && this.seconds(this.preRoll) > PRE_ROLL_SECONDS)
      this.preRoll.shift();
    if (this.paused) return;

    const mode = this.mode;
    switch (mode.kind) {
      case "busy":
        return;
      case "window":
        if (step.started) {
          this.mode = { kind: "message", blocks: [...preRoll, samples] };
          this.set("listening");
        } else if (Date.now() > mode.until) {
          this.mode = { kind: "wake", blocks: null, checking: false, ignore: false };
          this.set("waiting");
        }
        return;
      case "message":
        mode.blocks.push(samples);
        if (step.silent >= this.pauseSeconds || this.seconds(mode.blocks) >= LONGEST_SECONDS)
          void this.finish(mode.blocks);
        return;
      case "wake":
        if (mode.ignore) {
          // The rest of something that wasn't the wake word: wait for a pause.
          if (step.silent >= WAKE_GAP_SECONDS) {
            this.mode = { kind: "wake", blocks: null, checking: false, ignore: false };
          }
          return;
        }
        if (mode.blocks === null) {
          if (!step.started) return;
          mode.blocks = [...preRoll];
        }
        // While the check runs the speech is kept, in case it was the wake word, up to the limit.
        if (this.seconds(mode.blocks) < LONGEST_SECONDS) mode.blocks.push(samples);
        if (
          !mode.checking &&
          (step.silent >= WAKE_GAP_SECONDS || this.seconds(mode.blocks) >= WAKE_CHECK_SECONDS)
        )
          void this.check(mode);
        return;
    }
  }

  /** Is the speech in progress the wake word? */
  private async check(mode: Extract<Mode, { kind: "wake" }>) {
    const blocks = mode.blocks ?? [];
    mode.checking = true;
    const text = await this.text(blocks, WAKE_CHECK_SECONDS);
    if (this.mode !== mode || this.stopped) return; // paused or stopped meanwhile
    if (text !== null && wakeWord(text) !== null) {
      // Keep listening until the owner's pause, then turn the whole thing into text.
      this.mode = { kind: "message", blocks: mode.blocks ?? [] };
      this.set("listening");
      return;
    }
    // Not the wake word: forget it, and ignore the rest of it if it is still going on.
    this.mode = { kind: "wake", blocks: null, checking: false, ignore: !this.ended };
  }

  private async finish(blocks: Float32Array[]) {
    this.mode = { kind: "busy" };
    this.set("transcribing");
    const text = await this.text(blocks, LONGEST_SECONDS);
    if (this.stopped) return;
    this.mode = { kind: "wake", blocks: null, checking: false, ignore: false };
    this.gate?.reset();
    const said = text === null ? null : (wakeWord(text) ?? text.trim());
    if (said) {
      this.set(this.paused ? "paused" : "waiting");
      this.events.onMessage(said);
    } else if (said === "") {
      // "Syrion" alone: a chime, and the next thing said is the message.
      this.events.onWake();
      this.followUp(8);
    } else {
      this.set(this.paused ? "paused" : "waiting");
    }
  }

  /** The words in some speech, or null when nothing could be heard. */
  private async text(blocks: Float32Array[], limit: number): Promise<string | null> {
    const length = blocks.reduce((sum, b) => sum + b.length, 0);
    const keep = Math.min(length, Math.floor(limit * this.rate));
    if (keep / this.rate < SHORTEST_SECONDS) return null;
    const all = new Float32Array(keep);
    let at = 0;
    for (const block of blocks) {
      if (at >= keep) break;
      const part = block.subarray(0, keep - at);
      all.set(part, at);
      at += part.length;
    }
    try {
      const { text } = await transcribe(encodeWav(downsample(all, this.rate)));
      return text.trim() || null;
    } catch (error) {
      const code = (error as { code?: unknown } | null)?.code;
      if (typeof code === "string" && PASSING.has(code)) return null;
      if (!this.stopped) {
        this.stop();
        this.events.onError(error);
      }
      return null;
    }
  }
}

/** Two short rising notes: Syrion heard its name and is listening. */
export function chime() {
  const context = audioContext();
  const gain = context.createGain();
  gain.connect(context.destination);
  const start = context.currentTime + 0.02;
  [660, 880].forEach((frequency, i) => {
    const tone = context.createOscillator();
    tone.type = "sine";
    tone.frequency.value = frequency;
    tone.connect(gain);
    tone.start(start + i * 0.1);
    tone.stop(start + i * 0.1 + 0.09);
  });
  gain.gain.setValueAtTime(0.12, start);
  gain.gain.setValueAtTime(0.12, start + 0.18);
  gain.gain.linearRampToValueAtTime(0, start + 0.2);
}
