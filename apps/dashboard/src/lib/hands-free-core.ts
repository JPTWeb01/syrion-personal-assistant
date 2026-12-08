/**
 * Hands-free voice without browser APIs, so it is unit-tested in plain Node (ADR-0051 amendment).
 *
 * `SpeechGate` tells speech from silence by loudness, block by block, so only speech is ever sent
 * to the runtime to be turned into text. `wakeWord` finds "Syrion" at the start of a transcript.
 */

/** Speech is at least this loud (RMS of samples in -1..1), and well above the room's noise. */
const MIN_SPEECH = 0.015;
const ABOVE_NOISE = 3;
/** Once speaking, quieter sounds still count, so a soft syllable doesn't end the speech. */
const KEEP_SPEAKING = 0.6;
/** Blocks in a row that must be loud before speech starts: a click or a knock is not speech. */
const START_BLOCKS = 2;
/** People pause for breath: a steady sound this long is the room (a fan, music), not speech. */
const LONGEST_SPEECH = 20;

export type GateStep = {
  /** Speech is going on now. */
  speech: boolean;
  /** Speech started with this block. */
  started: boolean;
  /** How long it has been quiet since the last speech, in seconds (0 while speaking). */
  silent: number;
};

export class SpeechGate {
  private noise = 0.003;
  private loud = 0;
  private speaking = false;
  private quiet = 0;
  private spoken = 0;

  constructor(private readonly blockSeconds: number) {}

  push(rms: number): GateStep {
    const threshold = Math.max(MIN_SPEECH, this.noise * ABOVE_NOISE);
    const isLoud = rms >= (this.speaking ? threshold * KEEP_SPEAKING : threshold);
    // The room's noise level follows quieter sounds quickly and louder ones very slowly (about
    // 40 s), so a fan that starts up stops counting as speech, but a sentence doesn't.
    this.noise =
      rms < this.noise
        ? Math.max(0.001, this.noise * 0.9 + rms * 0.1)
        : this.noise + (rms - this.noise) * 0.002;
    let started = false;
    if (isLoud) {
      this.loud += 1;
      if (!this.speaking && this.loud >= START_BLOCKS) {
        this.speaking = true;
        started = true;
      }
      if (this.speaking) {
        this.quiet = 0;
        this.spoken += this.blockSeconds;
        if (this.spoken >= LONGEST_SPEECH) {
          // Learn the steady sound as the room's noise, so it no longer counts.
          this.noise = Math.max(this.noise, rms);
          this.speaking = false;
          this.loud = 0;
          this.spoken = 0;
        }
      }
    } else {
      this.loud = 0;
      if (this.speaking) {
        this.quiet += this.blockSeconds;
        // A short gap inside a sentence is still speech; the caller decides when it has ended.
        if (this.quiet >= 0.3) {
          this.speaking = false;
          this.spoken = 0;
        }
      } else {
        this.quiet += this.blockSeconds;
      }
    }
    return { speech: this.speaking, started, silent: this.speaking ? 0 : this.quiet };
  }

  /** Forget the speech in progress (the room's noise level is kept). */
  reset() {
    this.loud = 0;
    this.speaking = false;
    this.quiet = 0;
    this.spoken = 0;
  }
}

/** The loudness of one block of samples. */
export function rms(samples: Float32Array): number {
  if (samples.length === 0) return 0;
  let sum = 0;
  for (const s of samples) sum += s * s;
  return Math.sqrt(sum / samples.length);
}

/**
 * How speech-to-text writes "Syrion" (it doesn't know the name): "Syrian", "Sirion", "Siri",
 * "Siri on", "Si Rionne", "Cyrian"… Measured with this PC's base.en model. The whole of the first
 * word, or the first two to four run together, must match: s or c, a vowel, r, a vowel, then
 * maybe a vowel and an n.
 */
const WAKE =
  /^(?:s|c|sh|z)(?:y|i|e|ee|ea|ie|igh|ei|ai|eye)?r{1,2}(?:i|y|e|ee|ia|io|ie|ea|ya|yo|eo)(?:a|o|u|e)?(?:n|nn|ne|nne)?$/;
/**
 * Whole phrases speech-to-text wrote for "Syrion" that the pattern can't cover, heard from the
 * owner's own headset (2026-12-08: "See you again", every time) and from Syrion's voice.
 */
const HEARD_AS = new Set(["seeyouagain", "seeyaagain", "cyouagain", "seeyouagin", "seeyourealon"]);
const GREETING = new Set(["hey", "hi", "ok", "okay", "oh"]);

/**
 * When `text` starts with the wake word, what was said after it ("" when nothing was); otherwise
 * null. A greeting before it ("Hey Syrion") is allowed too.
 */
export function wakeWord(text: string): string | null {
  const words = text.trim().split(/\s+/).filter(Boolean);
  const letters = (word: string) => word.toLowerCase().replace(/[^a-z]/g, "");
  let first = 0;
  if (words.length > 1 && GREETING.has(letters(words[0] ?? ""))) first = 1;
  // The longest match wins, so "Siri on" is the name, not "Siri" and then "on".
  for (let count = Math.min(4, words.length - first); count >= 1; count--) {
    const joined = words
      .slice(first, first + count)
      .map(letters)
      .join("");
    if (joined && (WAKE.test(joined) || HEARD_AS.has(joined))) {
      return words
        .slice(first + count)
        .join(" ")
        .replace(/^[\s,.;:!?-]+/, "")
        .trim();
    }
  }
  return null;
}
