/**
 * What the owner attaches to a chat message (ADR-0032): something already on screen, so no new
 * read or passkey is needed. Another page sets it and opens Chat, which takes it once. It lives in
 * this tab's memory only, like the Jobs page's last read, and is never written to storage.
 *
 * Job Finder's text and a note are untrusted data. The runtime cleans and fences an attachment and
 * tells the model it is data, not instructions; a request carrying one is always PRIVATE.
 */

import type { Guide, JobsResult, Match } from "@/lib/jobs";
import { BUCKETS, topMatches } from "@/lib/jobs";
import type { ChatMessage } from "@/lib/runtime";

export type Attachment = NonNullable<ChatMessage["attachment"]>;
export type AttachmentKind = Attachment["kind"];

/** The runtime's limits (chat/attachments.py). */
export const TEXT_CHARS = 40_000;
const TITLE_CHARS = 200;
/** How many of today's best matches the compact list carries. */
export const TOP_COUNT = 20;
/** The model that holds the longest attachment on this PC: 16k tokens of context. */
export const LONG_CONTEXT_MODEL = "gemma3:4b";

export const KIND_LABELS: Record<AttachmentKind, string> = {
  job: "Job match",
  jobs: "Today's top matches",
  guide: "Study guide",
  note: "Note",
};

let pending: Attachment | null = null;

/** Sets what Chat attaches next time it opens in this tab. */
export function attach(attachment: Attachment): void {
  pending = attachment;
}

/** What another page attached for Chat, if anything. */
export function pendingAttachment(): Attachment | null {
  return pending;
}

/** Chat has taken it: a later visit or reload starts without it. */
export function clearPendingAttachment(): void {
  pending = null;
}

function make(kind: AttachmentKind, title: string, text: string, trimmed = false): Attachment {
  const long = text.length > TEXT_CHARS;
  return {
    kind,
    title: title.slice(0, TITLE_CHARS),
    text: long ? text.slice(0, TEXT_CHARS) : text,
    trimmed: trimmed || long,
  };
}

function lines(title: string, items: string[]): string[] {
  return items.length > 0 ? ["", `${title}:`, ...items.map((item) => `- ${item}`)] : [];
}

function facts(match: Match): string[] {
  return [
    match.location,
    match.remote ? "remote" : "",
    match.contract ? "contract" : match.job_type.replaceAll("_", " "),
    match.salary,
  ].filter(Boolean);
}

export function matchAttachment(match: Match): Attachment {
  const text = [
    `${match.title} at ${match.company || "an unnamed company"}`,
    facts(match).join(" · "),
    `Score ${match.score}${match.eligible ? "" : " (not eligible)"}.`,
    match.found ? `Found ${match.found}.` : "",
    match.url ? `Posting: ${match.url}` : "",
    ...lines("Why it fits", match.why),
    ...lines("Gaps", match.gaps),
    ...(match.score_reason ? ["", `About the score: ${match.score_reason}`] : []),
    ...(match.company_summary ? ["", `About the company: ${match.company_summary}`] : []),
    ...(match.tech_stack.length > 0 ? ["", `Tech stack: ${match.tech_stack.join(", ")}`] : []),
    ...lines(
      "Facts",
      match.facts.map((fact) => fact.fact),
    ),
    ...(match.letter
      ? [
          "",
          `Cover letter${match.letter_subject ? ` (${match.letter_subject})` : ""}:`,
          match.letter,
        ]
      : []),
    ...lines(
      "Interview prep",
      match.questions.map(
        (q) =>
          `${q.type ? `${q.type}: ` : ""}${q.question}${
            q.talking_points.length > 0 ? ` (points: ${q.talking_points.join("; ")})` : ""
          }`,
      ),
    ),
    ...lines("Questions to ask them", match.ask_them),
  ]
    .filter((line, index, all) => line !== "" || (index > 0 && all[index - 1] !== ""))
    .join("\n");
  return make("job", `${match.title} · ${match.company}`, text, match.trimmed);
}

export function topAttachment(result: JobsResult): Attachment | null {
  const top = topMatches(result).slice(0, TOP_COUNT);
  if (top.length === 0) return null;
  const text = top
    .map((match, index) => {
      const where = [BUCKETS[match.bucket] ?? match.bucket, ...facts(match)].filter(Boolean);
      return `${index + 1}. [${match.score}] ${match.title} · ${match.company} · ${where.join(" · ")}`;
    })
    .join("\n");
  const date = result.brief.date ? ` (${result.brief.date})` : "";
  return make("jobs", `Today's top ${top.length}${date}`, text);
}

export function guideAttachment(guide: Guide): Attachment {
  const text = [
    ...(guide.note ? [guide.note, ""] : []),
    ...guide.sections.flatMap((section) => [section.title, section.text, ""]),
  ]
    .join("\n")
    .trim();
  return make("guide", guide.project, text, guide.trimmed);
}

export function noteAttachment(path: string, text: string): Attachment {
  return make("note", path, text);
}

/** UTF-8 bytes of a value as JSON, as the relay's sealed message counts it. */
function jsonBytes(value: unknown): number {
  return new TextEncoder().encode(JSON.stringify(value)).length;
}

/**
 * The phone's attachment, cut to fit one sealed message with the frame around it, or null when the
 * message alone leaves no room. The cut never splits a character.
 */
export function fitAttachment(
  frame: Record<string, unknown>,
  attachment: Attachment,
  budget: number,
): Attachment | null {
  if (jsonBytes({ ...frame, attachment }) <= budget) return attachment;
  const chars = Array.from(attachment.text);
  const sized = (count: number): Attachment => ({
    ...attachment,
    text: chars.slice(0, count).join(""),
    trimmed: true,
  });
  let low = 0;
  let high = chars.length;
  while (low < high) {
    const mid = Math.ceil((low + high) / 2);
    if (jsonBytes({ ...frame, attachment: sized(mid) }) <= budget) low = mid;
    else high = mid - 1;
  }
  // Too little left to be worth sending: the owner shortens the message instead.
  return low < 1000 ? null : sized(low);
}
