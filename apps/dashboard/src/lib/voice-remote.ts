/**
 * Voice on a paired phone (ADR-0059): this device's microphone and speaker, the PC's speech models,
 * through the relay. A sealed message holds at most 32 KiB, so a recording goes as 16 kHz G.711
 * mu-law (8 bits a sample, which the PC reads with a table, no decoder) in parts, and each spoken
 * piece comes back compressed: Opus, or AAC where this browser has no Opus.
 */
import { ApiError } from "@/lib/errors";
import { b64url, b64urlDecode } from "@/lib/relay/crypto";
import { currentLink } from "@/lib/relay/link";

/** The same as the PC's `relay_client/voice.py`. */
export const PART_BYTES = 22 * 1024;
/** Smaller pieces than on the PC, so each spoken piece is about one sealed message. */
export const REMOTE_PIECE_CHARS = 150;
const WAV_HEADER = 44;

function link() {
  const live = currentLink();
  if (!live) throw new ApiError(401, "unauthenticated");
  return live;
}

/** One 16-bit sample as a G.711 mu-law byte. */
export function muLaw(sample: number): number {
  const sign = sample < 0 ? 0x80 : 0;
  const magnitude = Math.min(Math.abs(sample), 32635) + 0x84;
  let exponent = 7;
  for (let mask = 0x4000; (magnitude & mask) === 0 && exponent > 0; mask >>= 1) exponent--;
  const mantissa = (magnitude >> (exponent + 3)) & 0x0f;
  return ~(sign | (exponent << 4) | mantissa) & 0xff;
}

/** The 16-bit samples of the dashboard's own 16 kHz WAV (`encodeWav`), as mu-law. */
export function wavToMuLaw(wav: ArrayBuffer): Uint8Array {
  const view = new DataView(wav);
  const count = Math.max(0, Math.floor((wav.byteLength - WAV_HEADER) / 2));
  const out = new Uint8Array(count);
  for (let i = 0; i < count; i++) out[i] = muLaw(view.getInt16(WAV_HEADER + i * 2, true));
  return out;
}

function clipId(): string {
  return Array.from(globalThis.crypto.getRandomValues(new Uint8Array(16)), (byte) =>
    byte.toString(16).padStart(2, "0"),
  ).join("");
}

/** A recording heard by the PC: every part is sent at once, and the last answer has the words. */
export async function remoteTranscribe(
  wav: ArrayBuffer,
): Promise<{ text: string; seconds: number }> {
  const audio = wavToMuLaw(wav);
  if (audio.length === 0) throw new ApiError(422, "audio_too_short");
  const live = link();
  const clip = clipId();
  const parts = Math.ceil(audio.length / PART_BYTES);
  const answers = await Promise.all(
    Array.from({ length: parts }, (_, part) =>
      live.request<{ text?: string; seconds?: number }>("voice.hear", {
        clip,
        part,
        parts,
        audio: b64url(audio.subarray(part * PART_BYTES, (part + 1) * PART_BYTES)),
      }),
    ),
  );
  const heard = answers.find((answer) => typeof answer.text === "string");
  if (!heard) throw new ApiError(502, "audio_format");
  return { text: heard.text ?? "", seconds: heard.seconds ?? 0 };
}

// -- the PC's voice, played here ------------------------------------------------------------------

export type SpokenFormat = "opus" | "aac";
let opusFailed = false;

/** Opus where this browser plays it, else AAC. */
export function spokenFormat(): SpokenFormat {
  if (opusFailed) return "aac";
  if (typeof document === "undefined") return "opus";
  const probe = document.createElement("audio");
  return probe.canPlayType('audio/ogg; codecs="opus"') ? "opus" : "aac";
}

/** This browser said it plays Opus but couldn't decode it: ask for AAC from now on. */
export function opusDidNotPlay(): boolean {
  if (opusFailed) return false;
  opusFailed = true;
  return true;
}

type Spoken = { format: SpokenFormat; audio: string; parts: number; clip?: string };

/** One piece of a reply in the PC's voice, compressed; long pieces come in more than one part. */
export async function remoteSpeak(text: string): Promise<ArrayBuffer> {
  const live = link();
  const first = await live.request<Spoken>("voice.speak", { text, format: spokenFormat() });
  const rest =
    first.parts > 1 && first.clip
      ? await Promise.all(
          Array.from({ length: first.parts - 1 }, (_, n) =>
            live.request<{ audio: string }>("voice.part", { clip: first.clip, part: n + 1 }),
          ),
        )
      : [];
  const encoded = [first.audio, ...rest.map((part) => part.audio)].join("");
  return b64urlDecode(encoded, encoded.length).slice().buffer;
}
