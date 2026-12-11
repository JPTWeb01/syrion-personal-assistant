/**
 * Voice helpers with no browser APIs, so they are unit-tested in plain Node (ADR-0051).
 *
 * The runtime accepts only 16 kHz mono 16-bit WAV, so the dashboard converts the microphone itself
 * and the runtime needs no audio decoder for what it receives.
 */

export const VOICE_RATE = 16_000;

/** Averages each output sample's window: a cheap low-pass, so speech stays clear at 16 kHz. */
export function downsample(input: Float32Array, fromRate: number, toRate = VOICE_RATE) {
  if (fromRate === toRate) return input.slice();
  if (fromRate < toRate) throw new Error("the microphone's rate is below 16 kHz");
  const ratio = fromRate / toRate;
  const length = Math.floor(input.length / ratio);
  const output = new Float32Array(length);
  for (let i = 0; i < length; i++) {
    const start = Math.floor(i * ratio);
    const end = Math.min(input.length, Math.floor((i + 1) * ratio));
    let sum = 0;
    for (let j = start; j < end; j++) sum += input[j] ?? 0;
    output[i] = end > start ? sum / (end - start) : 0;
  }
  return output;
}

/** A RIFF/WAVE file: PCM, mono, 16-bit, little-endian. */
export function encodeWav(samples: Float32Array, rate = VOICE_RATE): ArrayBuffer {
  const buffer = new ArrayBuffer(44 + samples.length * 2);
  const view = new DataView(buffer);
  const text = (at: number, value: string) => {
    for (let i = 0; i < value.length; i++) view.setUint8(at + i, value.charCodeAt(i));
  };
  text(0, "RIFF");
  view.setUint32(4, 36 + samples.length * 2, true);
  text(8, "WAVE");
  text(12, "fmt ");
  view.setUint32(16, 16, true); // fmt chunk size
  view.setUint16(20, 1, true); // PCM
  view.setUint16(22, 1, true); // mono
  view.setUint32(24, rate, true);
  view.setUint32(28, rate * 2, true); // bytes per second
  view.setUint16(32, 2, true); // bytes per frame
  view.setUint16(34, 16, true); // bits per sample
  text(36, "data");
  view.setUint32(40, samples.length * 2, true);
  for (let i = 0; i < samples.length; i++) {
    const s = Math.max(-1, Math.min(1, samples[i] ?? 0));
    view.setInt16(44 + i * 2, s < 0 ? s * 0x8000 : s * 0x7fff, true);
  }
  return buffer;
}

/** One citation inside brackets: `1`, `SOURCE 1`, `Source 1` or `n: SOURCE 1`. */
const CITE = String.raw`(?:n\s*:\s*)?(?:source\s*)?\d+`;
const MORE = String.raw`(?:\s*[,;&]\s*(?:and\s+)?${CITE})*`;
/** `[1]`, `[2, 5]`, `[SOURCE 4]`, `[n: SOURCE 2, SOURCE 5]`, `(SOURCE 8)`, `(source 3; source 4)`. */
const CITATION = new RegExp(
  String.raw`\s*(?:\[${CITE}${MORE}\]|\((?:n\s*:\s*)?source\s*\d+${MORE}\))`,
  "gi",
);
/** "SOURCE 3" or "SOURCE 1, 2, and 5" written into a sentence; said as "one of your notes". */
const SOURCE_IN_TEXT =
  /(^|[.!?]\s+)?\b(?:SOURCE|Source)S?\s+\d+((?:\s*,\s*(?:and\s+)?|\s+and\s+)(?:(?:SOURCE|Source)\s+)?\d+)*/g;
/** A lead-in about the sources rather than the data: "Based on the provided sources, ". */
const SOURCE_LEAD_IN =
  /(^|[.!?:]\s+|\n\s*)(?:based on|according to|from|in|in the context of) (?:the |your )?(?:provided |given |retrieved )?(?:sources?|notes?|passages?)(?: provided)?,\s*/gi;
/** "the provided sources" in the middle of a sentence; said as "your notes". */
const PROVIDED_SOURCES = /\bthe (?:provided|given|retrieved) (?:sources|passages)\b/gi;

function notesFor(before: string | undefined, more: string | undefined): string {
  const words = more ? "your notes" : "one of your notes";
  return before === undefined ? words : before + words[0]!.toUpperCase() + words.slice(1);
}

/**
 * What a reply sounds like read aloud: the words, without Markdown, code or the source markers.
 * The sources stay in the chat, under the reply; only what is said leaves them out.
 */
export function speechText(markdown: string): string {
  return markdown
    .replace(/```[\s\S]*?(```|$)/g, " (code block skipped) ")
    .replace(/`([^`]*)`/g, "$1")
    .replace(/!\[([^\]]*)\]\([^)]*\)/g, "$1")
    .replace(/\[([^\]]+)\]\([^)]*\)/g, "$1")
    .replace(CITATION, "")
    .replace(/^\s{0,3}(#{1,6}|>|[-*+]|\d+[.)])\s+/gm, "")
    .replace(SOURCE_LEAD_IN, (_, before: string) => before)
    .replace(SOURCE_IN_TEXT, (_, before?: string, more?: string) => notesFor(before, more))
    .replace(PROVIDED_SOURCES, "your notes")
    .replace(/(\*\*|__|\*|_|~~)(?=\S)([\s\S]*?\S)\1/g, "$2")
    .replace(/https?:\/\/\S+/g, "a link")
    .replace(/\s+/g, " ")
    .trim();
}

/**
 * Pieces of at most `max` characters, split at sentence ends where possible, so the first piece
 * plays quickly. Stops after `total` characters; `more` says something was left unread.
 */
export function speechChunks(text: string, max = 600, total = 6000) {
  const chunks: string[] = [];
  let rest = text.trim();
  let used = 0;
  while (rest && used < total) {
    const room = Math.min(max, total - used);
    let cut = rest.length <= room ? rest.length : -1;
    if (cut < 0) {
      const window = rest.slice(0, room);
      const sentence = Math.max(
        window.lastIndexOf(". "),
        window.lastIndexOf("! "),
        window.lastIndexOf("? "),
      );
      const space = window.lastIndexOf(" ");
      cut = sentence > room / 3 ? sentence + 1 : space > room / 3 ? space : room;
    }
    const piece = rest.slice(0, cut).trim();
    if (piece) chunks.push(piece);
    used += cut;
    rest = rest.slice(cut).trim();
  }
  return { chunks, more: rest.length > 0 };
}

/** "0:07" */
export function clock(seconds: number): string {
  const whole = Math.max(0, Math.floor(seconds));
  return `${Math.floor(whole / 60)}:${String(whole % 60).padStart(2, "0")}`;
}
