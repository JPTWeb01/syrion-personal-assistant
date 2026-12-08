/**
 * Hands-free voice (ADR-0051 amendment): speech is told from silence by loudness, and the wake
 * word is found however speech-to-text spelled it, but not in ordinary words.
 */
import { expect, test } from "@playwright/test";

import { SpeechGate, rms, wakeWord } from "../src/lib/hands-free-core";

const BLOCK = 0.085;

test("the wake word is found however speech-to-text wrote it", () => {
  // What this PC's base.en model wrote for "Syrion" in different voices and sentences.
  expect(wakeWord("Syrian, what time is it?")).toBe("what time is it?");
  expect(wakeWord("Syrian add note to my tests")).toBe("add note to my tests");
  expect(wakeWord("Siri.")).toBe("");
  expect(wakeWord("Syrion")).toBe("");
  expect(wakeWord("Si Rionne, what's on today?")).toBe("what's on today?");
  expect(wakeWord("Siri on, what's on today?")).toBe("what's on today?");
  expect(wakeWord("Sirion. Read my brief.")).toBe("Read my brief.");
  expect(wakeWord("Cyrian what's next")).toBe("what's next");
  expect(wakeWord("Hey Syrion, open my tasks")).toBe("open my tasks");
  expect(wakeWord("  serion   ")).toBe("");
  // What it wrote for the owner's "Syrion" through their headset, every time.
  expect(wakeWord("See you again")).toBe("");
  expect(wakeWord("See you again.")).toBe("");
  expect(wakeWord("See you again, what time is it?")).toBe("what time is it?");
  expect(wakeWord("Hey, see you again. Show my tasks.")).toBe("Show my tasks.");
  expect(wakeWord("See you real on, what's next?")).toBe("what's next?");
});

test("ordinary words and sentences are not the wake word", () => {
  for (const text of [
    "",
    "Okay, so what were we talking about?",
    "The Syrian news today.", // only at the start
    "Sorry, I was busy.",
    "Sir, your table is ready.",
    "Series three starts tonight.",
    "Cereal for breakfast",
    "Sierra Leone",
    "Hey there",
    "Hey",
    "See you",
    "See you tomorrow.",
    "See you later, bye.",
    "See you in a bit",
  ])
    expect(wakeWord(text), text).toBeNull();
});

test("speech starts after two loud blocks and is followed by quiet time", () => {
  const gate = new SpeechGate(BLOCK);
  for (let i = 0; i < 10; i++) expect(gate.push(0.002).speech).toBe(false);
  expect(gate.push(0.1)).toEqual({ speech: false, started: false, silent: expect.any(Number) });
  expect(gate.push(0.1)).toEqual({ speech: true, started: true, silent: 0 });
  expect(gate.push(0.08)).toEqual({ speech: true, started: false, silent: 0 });
  // A short dip inside a word is still speech.
  expect(gate.push(0.002).speech).toBe(true);
  // Then the quiet adds up block by block.
  let step = gate.push(0.002);
  for (let i = 0; i < 20; i++) step = gate.push(0.002);
  expect(step.speech).toBe(false);
  expect(step.silent).toBeCloseTo(BLOCK * 22, 5);
  // Speaking again resets it.
  gate.push(0.1);
  expect(gate.push(0.1)).toEqual({ speech: true, started: true, silent: 0 });
});

test("one loud click is not speech, and a noisy room raises the bar", () => {
  const gate = new SpeechGate(BLOCK);
  gate.push(0.002);
  expect(gate.push(0.5).speech).toBe(false);
  expect(gate.push(0.002).speech).toBe(false);
  // A fan starts at 0.02: it seems like speech at first, but after 20 s it is the room's noise.
  const noisy = new SpeechGate(BLOCK);
  noisy.push(0.02);
  expect(noisy.push(0.02).speech).toBe(true);
  for (let i = 0; i < 300; i++) noisy.push(0.02);
  expect(noisy.push(0.02).speech).toBe(false);
  expect(noisy.push(0.025).speech).toBe(false);
  noisy.push(0.2);
  expect(noisy.push(0.2).speech).toBe(true);
});

test("reset forgets the speech in progress", () => {
  const gate = new SpeechGate(BLOCK);
  gate.push(0.1);
  gate.push(0.1);
  gate.reset();
  expect(gate.push(0.002)).toEqual({ speech: false, started: false, silent: BLOCK });
});

test("loudness is the root mean square", () => {
  expect(rms(new Float32Array([]))).toBe(0);
  expect(rms(new Float32Array([0.5, -0.5, 0.5, -0.5]))).toBeCloseTo(0.5, 6);
});
