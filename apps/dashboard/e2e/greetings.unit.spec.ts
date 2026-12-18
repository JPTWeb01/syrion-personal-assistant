/**
 * "Syrion" alone in Hands-free gets a spoken greeting (ADR-0053): polite, suited to the time of
 * day, picked at random and never the same twice in a row.
 */
import { expect, test } from "@playwright/test";

import {
  ACKNOWLEDGEMENTS,
  greeting,
  greetingsFor,
  partOfDay,
  wakeReplies,
} from "../src/lib/greetings";

const at = (hour: number) => new Date(2026, 11, 11, hour, 15);

test("the part of day matches the runtime's", () => {
  expect([0, 4, 5, 11, 12, 17, 18, 21, 22, 23].map(partOfDay)).toEqual([
    "night",
    "night",
    "morning",
    "morning",
    "afternoon",
    "afternoon",
    "evening",
    "evening",
    "night",
    "night",
  ]);
});

test("each time of day has its own greetings, and no wrong one", () => {
  const morning = greetingsFor(8);
  expect(morning.some((g) => g.startsWith("Good morning"))).toBe(true);
  expect(morning.some((g) => /afternoon|evening|tonight/i.test(g))).toBe(false);
  expect(greetingsFor(14).some((g) => /morning|evening|tonight/i.test(g))).toBe(false);
  expect(greetingsFor(19).some((g) => /morning|afternoon/i.test(g))).toBe(false);
  // "Good night" is a goodbye, never a greeting.
  for (const hour of [0, 8, 14, 19, 23])
    expect(greetingsFor(hour).some((g) => /good night/i.test(g))).toBe(false);
});

test("the greeting is picked at random from the right ones", () => {
  expect(greetingsFor(8)).toContain(greeting(at(8), () => 0));
  expect(greetingsFor(23)).toContain(greeting(at(23), () => 0.99));
  const seen = new Set(Array.from({ length: 40 }, () => greeting(at(9))));
  expect(seen.size).toBeGreaterThan(3);
});

test("the same greeting is never said twice in a row", () => {
  let last = greeting(at(10), () => 0);
  for (let i = 0; i < 30; i++) {
    const next = greeting(at(10), () => 0);
    expect(next).not.toBe(last);
    last = next;
  }
});

test("she greets once each time Chat opens, then answers in a word or two", () => {
  const reply = wakeReplies();
  expect(greetingsFor(8)).toContain(reply(at(8)));
  let last = reply(at(8), () => 0);
  expect(ACKNOWLEDGEMENTS).toContain(last);
  for (let i = 0; i < 20; i++) {
    const next = reply(at(8), () => 0);
    expect(ACKNOWLEDGEMENTS).toContain(next);
    expect(next).not.toBe(last);
    last = next;
  }
  for (const ack of ACKNOWLEDGEMENTS) expect(ack.split(" ").length).toBeLessThanOrEqual(3);
  // Opening Chat again greets again.
  expect(greetingsFor(8)).toContain(wakeReplies()(at(8)));
});
