/**
 * Voice helpers (ADR-0051): the WAV the dashboard sends is exactly what the runtime accepts
 * (16 kHz, mono, 16-bit PCM), and replies are read aloud as words in short pieces.
 */
import { expect, test } from "@playwright/test";

import {
  VOICE_RATE,
  clock,
  downsample,
  encodeWav,
  speechChunks,
  speechText,
} from "../src/lib/voice-audio";

test("the WAV header says 16 kHz, mono, 16-bit PCM", () => {
  const samples = new Float32Array([0, 0.5, -0.5, 1, -1, 2, -2]);
  const view = new DataView(encodeWav(samples));
  const text = (at: number) =>
    String.fromCharCode(...[0, 1, 2, 3].map((i) => view.getUint8(at + i)));
  expect(view.byteLength).toBe(44 + samples.length * 2);
  expect([text(0), text(8), text(12), text(36)]).toEqual(["RIFF", "WAVE", "fmt ", "data"]);
  expect(view.getUint32(4, true)).toBe(view.byteLength - 8);
  expect(view.getUint16(20, true)).toBe(1); // PCM
  expect(view.getUint16(22, true)).toBe(1); // mono
  expect(view.getUint32(24, true)).toBe(VOICE_RATE);
  expect(view.getUint32(28, true)).toBe(VOICE_RATE * 2);
  expect(view.getUint16(32, true)).toBe(2);
  expect(view.getUint16(34, true)).toBe(16);
  expect(view.getUint32(40, true)).toBe(samples.length * 2);
  // Clipped to the 16-bit range, never wrapped round.
  const pcm = [0, 1, 2, 3, 4, 5, 6].map((i) => view.getInt16(44 + i * 2, true));
  expect(pcm).toEqual([0, 16383, -16384, 32767, -32768, 32767, -32768]);
});

test("downsampling to 16 kHz keeps the length in step with the time", () => {
  const second48 = new Float32Array(48_000).fill(0.25);
  const out = downsample(second48, 48_000);
  expect(out.length).toBe(16_000);
  expect(out.every((v) => Math.abs(v - 0.25) < 1e-6)).toBe(true);
  expect(downsample(new Float32Array(44_100), 44_100).length).toBe(16_000);
  expect(downsample(new Float32Array(10), 16_000).length).toBe(10);
  expect(() => downsample(new Float32Array(10), 8_000)).toThrow();
});

test("a reply is read as words, without Markdown, code or links", () => {
  const reply = [
    "# Today",
    "**Three** things, see [the note](https://example.com/x) [1]:",
    "- Call `Ana`",
    "1. Pay rent at https://bank.example/pay",
    "```",
    "rm -rf /",
    "```",
    "> Done",
  ].join("\n");
  expect(speechText(reply)).toBe(
    "Today Three things, see the note: Call Ana Pay rent at a link (code block skipped) Done",
  );
});

test("a reply is read without its sources, which stay in the chat", () => {
  const reply = [
    "Based on the provided sources, RAG retrieves passages first [SOURCE 4].",
    "It is listed as a gap in two job ads [SOURCE 2, SOURCE 5, SOURCE 7] and one course [2, 5].",
    "One note (SOURCE 8) names the repository [8][3].",
    "According to your notes, Docker runs the backend [Source 1; Source 6].",
  ].join("\n");
  expect(speechText(reply)).toBe(
    "RAG retrieves passages first. It is listed as a gap in two job ads and one course. " +
      "One note names the repository. Docker runs the backend.",
  );
});

test("sources named inside a sentence are said as your notes", () => {
  const reply = [
    "As stated in SOURCE 3: MCP uses APIs.",
    "SOURCE 4 lists JavaScript concepts and SOURCE 5 details React.",
    "For example: SOURCE 1, 2, and 5 describe the project.",
    "The App Router is used. [n: SOURCE 4] It is not defined in the provided sources.",
    "Things changed. In the context of the provided sources, Docker builds the app.",
  ].join("\n");
  expect(speechText(reply)).toBe(
    "As stated in one of your notes: MCP uses APIs. " +
      "One of your notes lists JavaScript concepts and one of your notes details React. " +
      "For example: your notes describe the project. " +
      "The App Router is used. It is not defined in your notes. " +
      "Things changed. Docker builds the app.",
  );
});

test("what the sources say is still read, and other brackets are kept", () => {
  expect(speechText("The sources do not list any Docker project.")).toBe(
    "The sources do not list any Docker project.",
  );
  expect(speechText("Pay [about 20 dollars] by Friday.")).toBe("Pay [about 20 dollars] by Friday.");
});

test("long replies are split at sentence ends and capped", () => {
  const sentence = "This is one sentence of the reply. ";
  const text = sentence.repeat(60).trim(); // about 2100 characters
  const { chunks, more } = speechChunks(text, 600, 6000);
  expect(more).toBe(false);
  expect(chunks.length).toBeGreaterThan(3);
  for (const chunk of chunks) {
    expect(chunk.length).toBeLessThanOrEqual(600);
    expect(chunk.endsWith(".")).toBe(true);
  }
  expect(chunks.join(" ")).toBe(text);

  const capped = speechChunks(sentence.repeat(400), 600, 1200);
  expect(capped.more).toBe(true);
  expect(capped.chunks.join("").length).toBeLessThanOrEqual(1200);

  // No space at all: cut at the limit rather than send too much.
  expect(speechChunks("x".repeat(1500), 600).chunks.map((c) => c.length)).toEqual([600, 600, 300]);
  expect(speechChunks("   ").chunks).toEqual([]);
});

test("the recording clock reads minutes and seconds", () => {
  expect(clock(0)).toBe("0:00");
  expect(clock(7.9)).toBe("0:07");
  expect(clock(60)).toBe("1:00");
});
