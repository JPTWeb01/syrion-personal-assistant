/**
 * Voice on a phone (ADR-0059): recordings go to the PC as G.711 mu-law, which the PC reads back
 * with a table, so the encoder must match the standard exactly.
 */
import { expect, test } from "@playwright/test";

import { encodeWav } from "../src/lib/voice-audio";
import { PART_BYTES, REMOTE_PIECE_CHARS, muLaw, wavToMuLaw } from "../src/lib/voice-remote";

/** The standard's decoder, as the PC's table holds it. */
function fromMuLaw(byte: number): number {
  const u = ~byte & 0xff;
  const magnitude = (((u & 0x0f) << 3) + 0x84) << ((u & 0x70) >> 4);
  return u & 0x80 ? 0x84 - magnitude : magnitude - 0x84;
}

test("silence and the loudest samples encode as the standard says", () => {
  expect(muLaw(0)).toBe(0xff);
  expect(muLaw(32767)).toBe(0x80);
  expect(muLaw(-32768)).toBe(0x00);
  expect(muLaw(-1)).toBe(0x7f);
});

test("every sample comes back close to itself", () => {
  for (let sample = -32768; sample <= 32767; sample += 7) {
    const back = fromMuLaw(muLaw(sample));
    // mu-law keeps about 3% of the level, more than enough for speech-to-text.
    expect(Math.abs(back - sample)).toBeLessThanOrEqual(Math.max(8, Math.abs(sample) * 0.04));
  }
});

test("a recording is its samples after the WAV header, one byte each", () => {
  const wav = encodeWav(new Float32Array([0, 0.5, -0.5, 1, -1]));
  const bytes = wavToMuLaw(wav);
  expect(bytes).toHaveLength(5);
  expect(bytes[0]).toBe(0xff);
  expect(bytes[3]).toBe(0x80);
  expect(fromMuLaw(bytes[1]!)).toBeGreaterThan(15000);
  expect(fromMuLaw(bytes[2]!)).toBeLessThan(-15000);
});

test("a part fits one sealed message and a spoken piece is short", () => {
  // 32 KiB sealed, as base64url inside JSON.
  expect(Math.ceil(PART_BYTES / 3) * 4 + 200).toBeLessThan(32 * 1024);
  expect(REMOTE_PIECE_CHARS).toBeLessThanOrEqual(200);
});
