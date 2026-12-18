/**
 * What Syrion says when the owner says "Syrion" alone in Hands-free (ADR-0053): a short, polite
 * greeting that suits the time of day, picked at random and never the same twice in a row.
 * Without browser APIs, so it is unit-tested in plain Node.
 */

export type PartOfDay = "morning" | "afternoon" | "evening" | "night";

/** Morning 5 to 11, afternoon 12 to 17, evening 18 to 21, night 22 to 4 (as the runtime says). */
export function partOfDay(hour: number): PartOfDay {
  if (hour >= 5 && hour < 12) return "morning";
  if (hour >= 12 && hour < 18) return "afternoon";
  if (hour >= 18 && hour < 22) return "evening";
  return "night";
}

const BY_TIME: Record<PartOfDay, readonly string[]> = {
  morning: [
    "Good morning. How may I help you today?",
    "Good morning. I'm here and ready.",
    "Good morning. What can I do for you?",
    "Morning. I'm listening.",
  ],
  afternoon: [
    "Good afternoon. How may I help?",
    "Good afternoon. I'm listening.",
    "Good afternoon. What can I do for you?",
  ],
  evening: [
    "Good evening. How may I help you?",
    "Good evening. I'm here.",
    "Good evening. What can I do for you?",
  ],
  // "Good night" is a goodbye, so it is never a greeting.
  night: [
    "I'm here. How may I help you tonight?",
    "Still up? I'm listening.",
    "Yes? What can I do for you tonight?",
  ],
};

/** Greetings for any time of day. */
const ANY_TIME: readonly string[] = [
  "Yes? I'm listening.",
  "At your service. What do you need?",
  "I'm here. How can I help?",
  "Yes, how may I help?",
];

export function greetingsFor(hour: number): readonly string[] {
  return [...BY_TIME[partOfDay(hour)], ...ANY_TIME];
}

let last: string | null = null;

/** A greeting for `now`, picked with `random` (0 to under 1), not the one said last time. */
export function greeting(now: Date = new Date(), random: () => number = Math.random): string {
  const choices = greetingsFor(now.getHours()).filter((g) => g !== last);
  const picked = choices[Math.min(choices.length - 1, Math.floor(random() * choices.length))]!;
  last = picked;
  return picked;
}

/**
 * Said instead of a greeting once she has greeted the owner since Chat opened: a word or two, so
 * the owner can go on at once.
 */
export const ACKNOWLEDGEMENTS: readonly string[] = [
  "Yes?",
  "Go ahead.",
  "I'm listening.",
  "Yes, go on.",
  "Listening.",
];

/**
 * What she says each time "Syrion" is said alone, for one opening of Chat: the greeting the first
 * time, then a short acknowledgement, never the same one twice in a row.
 */
export function wakeReplies(): (now?: Date, random?: () => number) => string {
  let greeted = false;
  let lastAck: string | null = null;
  return (now = new Date(), random = Math.random) => {
    if (!greeted) {
      greeted = true;
      return greeting(now, random);
    }
    const choices = ACKNOWLEDGEMENTS.filter((a) => a !== lastAck);
    const picked = choices[Math.min(choices.length - 1, Math.floor(random() * choices.length))]!;
    lastAck = picked;
    return picked;
  };
}
