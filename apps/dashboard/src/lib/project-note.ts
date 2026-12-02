/**
 * Project notes and their repositories (ADR-0035): the `repo:` frontmatter line that names a
 * project's folder inside the projects folder, a suggestion for it from the note's own "Local
 * folder:" line, and the template for a new project note. Adding the line is an ordinary edit card;
 * the runtime checks the name again before anything is read.
 */

const REPO_LINE = /^repo\s*:\s*(.*?)\s*$/i;

/** The frontmatter's lines and where it closes, or null when the note has none. */
function frontmatter(lines: string[]): number | null {
  if (lines[0]?.trim() !== "---") return null;
  for (let index = 1; index < Math.min(lines.length, 40); index++) {
    const line = (lines[index] ?? "").trim();
    if (line === "---" || line === "...") return index;
  }
  return null;
}

/** The `repo:` value in the note's frontmatter, as the runtime reads it, or null. */
export function repoLine(text: string): string | null {
  const lines = text.replace(/^\ufeff/, "").split("\n");
  const close = frontmatter(lines);
  if (close === null) return null;
  for (const line of lines.slice(1, close)) {
    const found = REPO_LINE.exec(line.replace(/\r$/, ""));
    if (found) {
      const value = (found[1] ?? "")
        .trim()
        .replace(/^['"]|['"]$/g, "")
        .trim();
      return value || null;
    }
  }
  return null;
}

/** Whether a `repo:` value looks like a folder below the projects folder (the runtime checks it). */
export function validRepo(value: string): boolean {
  const names = value.trim().split(/[\\/]/).filter(Boolean);
  return (
    names.length > 0 &&
    names.length <= 4 &&
    value.length <= 200 &&
    names.every((name) => !name.startsWith(".") && !name.includes(":") && name.trim() === name)
  );
}

/**
 * A `repo:` value suggested by the note's "Local folder:" line, relative to the projects folder:
 * "- Local folder: Documents\git-project\DevQuiz" with projects "C:\...\git-project" gives "DevQuiz".
 */
export function suggestRepo(text: string, projects: string | null): string {
  const line = text.split("\n").find((l) => /local folder\s*:/i.test(l));
  if (!line) return "";
  const path = line
    .replace(/^.*local folder\s*:\s*/i, "")
    .replace(/[`*]/g, "")
    .trim();
  const names = path.split(/[\\/]/).filter(Boolean);
  const root = projects?.split(/[\\/]/).filter(Boolean).pop()?.toLowerCase();
  const at = root ? names.findIndex((name) => name.toLowerCase() === root) : -1;
  const rest = at >= 0 ? names.slice(at + 1) : names.slice(-1);
  return rest.join("/");
}

/** The note with its `repo:` line set: replaced if there is one, added to the frontmatter if not. */
export function withRepoLine(text: string, repo: string): string {
  const value = repo.trim().replaceAll("\\", "/");
  const lines = text.split("\n");
  const close = frontmatter(lines);
  if (close === null) return `---\nrepo: ${value}\n---\n${text}`;
  const existing = lines.slice(1, close).findIndex((line) => REPO_LINE.test(line));
  if (existing >= 0) lines[existing + 1] = `repo: ${value}`;
  else lines.splice(close, 0, `repo: ${value}`);
  return lines.join("\n");
}

/** A new project note, with the sections a refresh fills in. */
export function projectTemplate(name: string, repo: string, today: string): string {
  const title = name.trim() || "Project";
  return [
    "---",
    "status: active",
    `updated: ${today}`,
    ...(repo.trim() ? [`repo: ${repo.trim().replaceAll("\\", "/")}`] : []),
    "---",
    `# ${title}`,
    "",
    "## Goal",
    "",
    "## Stack",
    "",
    "## Now",
    "",
    "## Next",
    "",
    "## Decisions",
    "",
    "## Links",
    "",
  ].join("\n");
}
