/**
 * Job Finder's matches as `jobfinder.read` returns them (ADR-0031), and the last read kept in
 * memory so Home can show the brief without another approval. Nothing is saved in the browser:
 * job data is PRIVATE, so it lives only as long as this tab, and a reload starts empty.
 */

import { useSyncExternalStore } from "react";

export type Question = { type: string; question: string; talking_points: string[] };
export type Fact = { fact: string; source: string | null };

export type Match = {
  id: string;
  title: string;
  company: string;
  location: string;
  remote: boolean;
  contract: boolean;
  job_type: string;
  salary: string;
  source: string;
  bucket: string;
  posted: string | null;
  found: string | null;
  url: string | null;
  score: number;
  eligible: boolean;
  why: string[];
  gaps: string[];
  score_reason: string;
  company_summary: string;
  tech_stack: string[];
  facts: Fact[];
  letter_subject: string;
  letter: string;
  questions: Question[];
  ask_them: string[];
  /** Shortened by the PC to fit one message to the phone; the full match is on the PC. */
  trimmed?: boolean;
};

export type Brief = { date: string | null; new: number; top: string[] };

/** The newest daily report's lesson and search summary (8a-2a), as plain text. */
export type Report = {
  date: string;
  lesson: { topic: string; text: string } | null;
  search: string | null;
  /** Shortened by the PC to fit one message to the phone. */
  trimmed?: boolean;
};

/** A study guide Job Finder's study agent wrote about one of the owner's projects (8a-2a). */
export type Guide = {
  project: string;
  note: string;
  sections: { title: string; text: string }[];
  /** Its last sections left out on the phone, to fit one message; the whole guide is on the PC. */
  trimmed?: boolean;
};

export type JobsResult = {
  fetched: boolean;
  fetch_problem: string | null;
  commit: string;
  committed: string;
  matches: Match[];
  skipped: number;
  brief: Brief;
  /** Absent from a PC whose runtime predates 8a-2a. */
  report?: Report | null;
  guides?: Guide[];
};

export type JobsRead = { result: JobsResult; readAt: number };

let last: JobsRead | null = null;
const listeners = new Set<() => void>();

export function rememberJobs(result: JobsResult, readAt = Date.now()): void {
  last = { result, readAt };
  for (const listener of listeners) listener();
}

export function forgetJobs(): void {
  last = null;
  for (const listener of listeners) listener();
}

function subscribe(listener: () => void): () => void {
  listeners.add(listener);
  return () => listeners.delete(listener);
}

/** The last read in this tab, or null. */
export function useLastJobs(): JobsRead | null {
  return useSyncExternalStore(
    subscribe,
    () => last,
    () => null,
  );
}

export const FETCH_PROBLEMS: Record<string, string> = {
  sign_in:
    "GitHub didn't accept your saved sign-in, so this is the copy fetched last time. On this PC, run `git fetch` in Job Finder's folder once to sign in again.",
  offline: "GitHub couldn't be reached, so this is the copy fetched last time.",
  timeout: "GitHub took too long to answer, so this is the copy fetched last time.",
  fetch_failed: "Fetching from GitHub failed, so this is the copy fetched last time.",
};

export const BUCKETS: Record<string, string> = {
  remote_canada: "Remote, Canada",
  remote_worldwide: "Remote, worldwide",
  ottawa: "Ottawa",
};

/** The brief's best matches, in the brief's order. */
export function topMatches(result: JobsResult): Match[] {
  const byId = new Map(result.matches.map((match) => [match.id, match]));
  return result.brief.top.flatMap((id) => {
    const match = byId.get(id);
    return match ? [match] : [];
  });
}
