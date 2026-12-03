/**
 * Project notes (ADR-0035): the page reads the `repo:` line the way the runtime does, suggests one
 * from the note's "Local folder:" line, adds it to the frontmatter and offers a template whose
 * sections a refresh can fill.
 */
import { expect, test } from "@playwright/test";

import { noteEdits } from "../src/lib/note-edits";
import {
  projectTemplate,
  repoLine,
  suggestRepo,
  validRepo,
  withRepoLine,
} from "../src/lib/project-note";
import { RENEWALS_PATH, renewalsTemplate } from "../src/lib/renewals";

const NOTE =
  "---\nstatus: active\nupdated: 2026-11-01\n---\n# DevQuiz\n\n## Links\n- Local folder: Documents\\git-project\\DevQuiz\n";
const PROJECTS = "C:\\Users\\you\\Documents\\git-project";

test("the repo line is read only from the frontmatter", () => {
  expect(repoLine("---\nrepo: DevQuiz\n---\n")).toBe("DevQuiz");
  expect(repoLine("\ufeff---\nREPO: 'A/B'\n---\n")).toBe("A/B");
  expect(repoLine("# X\nrepo: DevQuiz\n")).toBeNull();
  expect(repoLine("---\nstatus: a\n---\nrepo: DevQuiz\n")).toBeNull();
  expect(repoLine("---\nrepo:\n---\n")).toBeNull();
  expect(repoLine(NOTE)).toBeNull();
});

test("a repo name is suggested from the Local folder line", () => {
  expect(suggestRepo(NOTE, PROJECTS)).toBe("DevQuiz");
  const nested =
    "- Local folder: Documents\\git-project\\Syrion-Ecosystem\\Syrion-Personal-Assistant";
  expect(suggestRepo(nested, PROJECTS)).toBe("Syrion-Ecosystem/Syrion-Personal-Assistant");
  expect(suggestRepo("- Local folder: D:\\code\\pamangan", PROJECTS)).toBe("pamangan");
  expect(suggestRepo("# No folder line\n", PROJECTS)).toBe("");
});

test("odd repo names are refused before a card", () => {
  for (const value of ["", ".git", "C:/x", "a/b/c/d/e", "a /b"])
    expect(validRepo(value)).toBe(false);
  for (const value of ["DevQuiz", "Syrion-Ecosystem/App", "A\\B"])
    expect(validRepo(value)).toBe(true);
});

test("the repo line joins the frontmatter as one small edit", () => {
  const after = withRepoLine(NOTE, "DevQuiz");
  expect(repoLine(after)).toBe("DevQuiz");
  expect(after).toContain("updated: 2026-11-01\nrepo: DevQuiz\n---\n");
  expect(noteEdits(NOTE, after)).toHaveLength(1);
  expect(repoLine(withRepoLine(after, "Other\\Repo"))).toBe("Other/Repo");
  expect(withRepoLine("# Plain\n", "X")).toBe("---\nrepo: X\n---\n# Plain\n");
});

test("the project template has the sections a refresh fills", () => {
  const text = projectTemplate("DevQuiz", "DevQuiz", "2026-12-02");
  expect(repoLine(text)).toBe("DevQuiz");
  expect(text).toContain("updated: 2026-12-02");
  for (const heading of ["## Goal", "## Stack", "## Now", "## Next", "## Decisions", "## Links"])
    expect(text.split(`${heading}\n`)).toHaveLength(2);
  expect(repoLine(projectTemplate("", "", "2026-12-02"))).toBeNull();
});

test("the renewals template starts with an example a year out", () => {
  expect(RENEWALS_PATH).toBe("02_Areas/Renewals.md");
  const text = renewalsTemplate("2026-12-03");
  expect(text.startsWith("# Renewals\n")).toBe(true);
  expect(text).toContain("\n- 2027-12-03 Example renewal\n");
  expect(text).toContain("amounts and long numbers are left out");
});
