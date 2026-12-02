/**
 * The Notes page's edit pieces (ADR-0030): applied the way the runtime applies them, they always give
 * the edited text back, each piece is found exactly once, and an unchanged note sends nothing.
 */
import { expect, test } from "@playwright/test";

import { applyEdits, MAX_EDITS, noteEdits } from "../src/lib/note-edits";

const NOTE = "---\nstatus: active\n---\n# Syrion\n## Now\n- Phase 6a\n## Next\n- Phase 6b\n";

function roundTrip(before: string, after: string) {
  const edits = noteEdits(before, after);
  expect(applyEdits(before, edits)).toBe(after);
  for (const edit of edits) if (edit.old) expect(before.split(edit.old).length).toBe(2);
  expect(edits.length).toBeLessThanOrEqual(MAX_EDITS);
  return edits;
}

test("an unchanged note sends nothing", () => {
  expect(noteEdits(NOTE, NOTE)).toEqual([]);
});

test("one changed line is one small piece", () => {
  const edits = roundTrip(NOTE, NOTE.replace("- Phase 6a\n", "- Phase 6b-1\n"));
  expect(edits).toEqual([{ old: "- Phase 6a\n", new: "- Phase 6b-1\n" }]);
});

test("a repeated line is widened until it is found once", () => {
  const before = "- [ ] todo\n## A\n- [ ] todo\n## B\n";
  const edits = roundTrip(before, "- [ ] todo\n## A\n- [x] todo\n## B\n");
  expect(edits).toHaveLength(1);
  expect(edits[0]?.old).not.toBe("- [ ] todo\n");
});

test("an added line carries a neighbour so the piece isn't empty", () => {
  const edits = roundTrip(NOTE, NOTE.replace("## Next\n", "- Notes page buttons\n## Next\n"));
  expect(edits.every((edit) => edit.old.length > 0)).toBe(true);
});

test("edits at both ends, deletions and a missing final newline", () => {
  roundTrip(NOTE, "# Top\n" + NOTE + "- Part 8a");
  roundTrip(NOTE, NOTE.replace("## Now\n- Phase 6a\n", ""));
  roundTrip("one\ntwo", "one\ntwo\nthree\n");
  roundTrip("same\nsame\nsame\n", "same\nsame\n");
});

test("an empty note is filled with one piece", () => {
  expect(noteEdits("", "hello\n")).toEqual([{ old: "", new: "hello\n" }]);
});

test("many scattered changes stay within the runtime's limit", () => {
  const before = Array.from({ length: 300 }, (_, n) => `line ${n}\n`).join("");
  const after = before.replace(/line (\d*[05])\n/g, "changed $1\n");
  roundTrip(before, after);
});

test("random edits always round-trip", () => {
  let seed = 42;
  const random = (limit: number) => {
    seed = (seed * 1103515245 + 12345) % 2 ** 31;
    return seed % limit;
  };
  const words = ["a\n", "b\n", "## h\n", "- x\n", "\n", "c"];
  const word = () => words[random(words.length)] ?? "";
  for (let run = 0; run < 300; run++) {
    const before = Array.from({ length: random(12) }, word).join("");
    const lines = before.match(/[^\n]*\n|[^\n]+$/g) ?? [];
    for (let k = random(4); k >= 0; k--) {
      const at = random(lines.length + 1);
      if (random(2) && lines.length) lines.splice(at, 1);
      else lines.splice(at, 0, word());
    }
    roundTrip(before, lines.join(""));
  }
});
