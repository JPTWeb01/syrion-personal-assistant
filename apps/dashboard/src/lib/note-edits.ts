/**
 * Turn an edited note into the pieces `obsidian.edit_note` takes (ADR-0030): each `old` is a run of
 * whole lines from the note as it was read, found exactly once in it, and `new` is what replaces it.
 * The runtime applies them all at once and refuses them if the note changed meanwhile, so what the
 * owner approves on the card is exactly what gets written.
 */

export type NoteEdit = { old: string; new: string };

/** The runtime's limit on pieces per edit (MAX_EDITS in tools/notes.py). */
export const MAX_EDITS = 50;

/** Above this many line comparisons, skip the line diff and send one piece. */
const DIFF_CELLS = 4_000_000;

type Hunk = { a0: number; a1: number; b0: number; b1: number };

/** Lines with their "\n" kept, so joining them gives the text back exactly. */
function splitLines(text: string): string[] {
  return text.match(/[^\n]*\n|[^\n]+$/g) ?? [];
}

/** True when `piece` occurs exactly once in `text`, counting overlapping matches like the runtime. */
function isUnique(text: string, piece: string): boolean {
  const first = text.indexOf(piece);
  return first >= 0 && text.indexOf(piece, first + 1) < 0;
}

/** The changed line ranges, from a longest-common-subsequence of the lines between the shared ends. */
function diffHunks(a: string[], b: string[]): Hunk[] {
  let start = 0;
  while (start < a.length && start < b.length && a[start] === b[start]) start++;
  let endA = a.length;
  let endB = b.length;
  while (endA > start && endB > start && a[endA - 1] === b[endB - 1]) {
    endA--;
    endB--;
  }
  const n = endA - start;
  const m = endB - start;
  if (n === 0 && m === 0) return [];
  if (n === 0 || m === 0 || n * m > DIFF_CELLS)
    return [{ a0: start, a1: endA, b0: start, b1: endB }];

  // lengths[i][j]: the LCS of a[start+i..endA) and b[start+j..endB).
  const width = m + 1;
  const lengths = new Uint32Array((n + 1) * width);
  const lcs = (i: number, j: number): number => lengths[i * width + j] ?? 0;
  for (let i = n - 1; i >= 0; i--)
    for (let j = m - 1; j >= 0; j--)
      lengths[i * width + j] =
        a[start + i] === b[start + j]
          ? lcs(i + 1, j + 1) + 1
          : Math.max(lcs(i + 1, j), lcs(i, j + 1));

  const hunks: Hunk[] = [];
  let open: Hunk | null = null;
  let i = 0;
  let j = 0;
  while (i < n || j < m) {
    if (i < n && j < m && a[start + i] === b[start + j]) {
      if (open) hunks.push(open);
      open = null;
      i++;
      j++;
      continue;
    }
    open ??= { a0: start + i, a1: start + i, b0: start + j, b1: start + j };
    if (j < m && (i === n || lcs(i, j + 1) >= lcs(i + 1, j))) {
      j++;
      open.b1 = start + j;
    } else {
      i++;
      open.a1 = start + i;
    }
  }
  if (open) hunks.push(open);
  return hunks;
}

/** Join hunks that overlap or touch; the lines between two hunks are the same on both sides. */
function merge(hunks: Hunk[]): Hunk[] {
  const merged: Hunk[] = [];
  for (const hunk of hunks) {
    const last = merged.at(-1);
    if (last && hunk.a0 <= last.a1) {
      last.a1 = Math.max(last.a1, hunk.a1);
      last.b1 = Math.max(last.b1, hunk.b1);
    } else merged.push({ ...hunk });
  }
  return merged;
}

/**
 * The pieces that turn `before` into `after`; empty when nothing changed. Both use "\n" line breaks
 * (the runtime refuses "\r" and keeps the file's own line endings itself).
 */
export function noteEdits(before: string, after: string): NoteEdit[] {
  if (before === after) return [];
  if (before === "") return [{ old: "", new: after }];
  const a = splitLines(before);
  const b = splitLines(after);
  let hunks = diffHunks(a, b);
  const first = hunks[0];
  const last = hunks.at(-1);
  if (hunks.length > MAX_EDITS && first && last)
    hunks = [{ a0: first.a0, a1: last.a1, b0: first.b0, b1: last.b1 }];

  // Widen each piece with neighbouring lines until it is non-empty and found only once.
  for (let settled = false; !settled;) {
    settled = true;
    for (const hunk of hunks) {
      const old = a.slice(hunk.a0, hunk.a1).join("");
      if (old && isUnique(before, old)) continue;
      settled = false;
      if (hunk.a0 > 0) {
        hunk.a0--;
        hunk.b0--;
      } else if (hunk.a1 < a.length) {
        hunk.a1++;
        hunk.b1++;
      } else return [{ old: before, new: after }]; // the whole note: always found once
    }
    hunks = merge(hunks);
  }
  return hunks.map((hunk) => ({
    old: a.slice(hunk.a0, hunk.a1).join(""),
    new: b.slice(hunk.b0, hunk.b1).join(""),
  }));
}

/** Apply pieces the way the runtime does (apply_edits in tools/notes.py); used by the tests. */
export function applyEdits(text: string, edits: NoteEdit[]): string {
  const [only] = edits;
  if (edits.length === 1 && only && only.old === "") return only.new;
  const spans = edits
    .map((edit) => {
      const start = text.indexOf(edit.old);
      if (start < 0 || text.indexOf(edit.old, start + 1) >= 0) throw new Error("not unique");
      return { start, end: start + edit.old.length, value: edit.new };
    })
    .sort((x, y) => x.start - y.start);
  let out = "";
  let position = 0;
  for (const span of spans) {
    if (span.start < position) throw new Error("overlap");
    out += text.slice(position, span.start) + span.value;
    position = span.end;
  }
  return out + text.slice(position);
}
