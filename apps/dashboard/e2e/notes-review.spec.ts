/** The weekly project review on the Notes page (ADR-0040). */
import AxeBuilder from "@axe-core/playwright";
import { expect, test, type Page, type WebSocketRoute } from "@playwright/test";

const NOW = Math.floor(Date.now() / 1000);
const VAULT = "C:\\Vault";
const PROJECTS = "C:\\Users\\you\\Documents\\git-project";

const SESSION = {
  created_at: NOW,
  expires_at: NOW + 3600,
  idle_expires_at: NOW + 900,
  passkey_id: "0".repeat(32),
  passkey_label: "Test PC",
};

function approval(id: string, tool: string, target: string, params: Record<string, unknown>) {
  return {
    approval_id: id.repeat(32),
    operation_hash: "e".repeat(64),
    agent_id: "notes",
    tool,
    target,
    params,
    scope: "x",
    data_read: "The commit messages of the last 7 days in each project's repository.",
    data_written_or_sent: "Nothing is written.",
    destination: "The local model on this PC",
    expected_result: "What changed in each project this week.",
    risks: "Approve this only on the PC.",
    risk_tier: tool === "projects.review" ? "R0" : "R1",
    reversible: true,
    created_at: NOW,
    expires_at: NOW + 300,
    provenance: { conversation_id: null, sources_read: [] },
  };
}

const READ = approval("r", "projects.review", PROJECTS, { since: "2026-11-27" });

function project(name: string, extra: Record<string, unknown>) {
  return {
    note: `03_Projects/${name}.md`,
    name,
    repo: name,
    code: null,
    next: null,
    commits: [],
    left_out: 0,
    more: false,
    summary: [],
    by: "quiet",
    ...extra,
  };
}

const REVIEW = {
  day: "2026-12-03",
  week: "2026-W49",
  since: "2026-11-27",
  more: false,
  fallback: null as string | null,
  projects: [
    project("Syrion", {
      next: "Weekly review",
      commits: [
        { commit: "abc1234", date: "2026-12-02", subject: "feat(brief): add deadlines" },
        { commit: "def5678", date: "2026-12-01", subject: "fix(notes): keep the sort" },
      ],
      summary: ["Added deadlines to the brief.", "Fixed the inbox sort."],
      by: "model",
    }),
    project("Quiet", { next: "Wake it up" }),
    project("Ideas", { repo: null, code: "no_repo_line", by: "none" }),
  ],
};

type Frame = { type: string; [key: string]: unknown };

async function signedIn(page: Page, review: typeof REVIEW | null = null) {
  await page.route("**/api/auth/session", (route) => route.fulfill({ json: SESSION }));
  await page.route("**/api/approvals", (route) => route.fulfill({ json: [] }));
  await page.route("**/api/notes", (route) =>
    route.fulfill({
      json: {
        vault: VAULT,
        enabled: true,
        projects: PROJECTS,
        code_enabled: true,
        sort: null,
        review,
      },
    }),
  );
}

async function fakeSocket(page: Page, answer: (frame: Frame, ws: WebSocketRoute) => void) {
  const sent: Frame[] = [];
  await page.routeWebSocket("**/api/notes/ws", (ws) => {
    ws.onMessage((message) => {
      const frame = JSON.parse(String(message)) as Frame;
      sent.push(frame);
      answer(frame, ws);
    });
  });
  return sent;
}

test("review this week: one card, then what changed and what's next", async ({ page }) => {
  await signedIn(page);
  let socket: WebSocketRoute | null = null;
  const sent = await fakeSocket(page, (frame, ws) => {
    socket = ws;
    if (frame.type === "review")
      ws.send(JSON.stringify({ type: "approval_needed", approval: READ }));
  });
  await page.goto("/notes/");
  const card = page.getByRole("region", { name: "Projects" });
  await card.getByRole("button", { name: "Review this week" }).click();
  await expect(page.getByRole("heading", { name: "Review your projects?" })).toBeVisible();
  expect(sent).toEqual([{ type: "review" }]);

  const server = () => socket as WebSocketRoute | null;
  server()?.send(
    JSON.stringify({
      type: "result",
      approval_id: READ.approval_id,
      tool: "projects.review",
      result: { since: "2026-11-27", projects: 3, with_repo: 2 },
    }),
  );
  await expect(page.getByText("Read 3 project notes, 2 with a repository.")).toBeVisible();
  server()?.send(JSON.stringify({ type: "reviewing" }));
  await expect(page.getByText("reviewing this week's commits")).toBeVisible();
  server()?.send(JSON.stringify({ type: "review", review: REVIEW }));
  await expect(page.getByRole("heading", { name: "Review your projects?" })).toBeHidden();

  const syrion = card.getByRole("listitem").filter({ hasText: "Next: Weekly review" });
  await expect(syrion).toContainText("2 commits");
  await expect(syrion).toContainText("Fixed the inbox sort.");
  await expect(syrion).toContainText("Added deadlines to the brief.");
  await expect(card.getByText("Quiet this week")).toBeVisible();
  await expect(card.getByText("no repo line")).toBeVisible();
  await expect(page.getByText("Review ready.")).toBeVisible();
  const results = await new AxeBuilder({ page })
    .withTags(["wcag2a", "wcag2aa", "wcag21a", "wcag21aa", "wcag22aa"])
    .analyze();
  expect(results.violations).toEqual([]);
});

test("without the local model the plain commit messages show, and saving needs the folder", async ({
  page,
}) => {
  const listed = {
    ...REVIEW,
    fallback: "no_model",
    projects: REVIEW.projects.map((p) =>
      p.by === "model" ? { ...p, summary: [], by: "list" } : p,
    ),
  };
  await signedIn(page, listed);
  const sent = await fakeSocket(page, (frame, ws) => {
    if (frame.type === "save_review")
      ws.send(
        JSON.stringify({
          type: "refused",
          code: "no_review_folder",
          detail: "the vault has no 04_Reviews folder",
        }),
      );
  });
  await page.goto("/notes/");
  const card = page.getByRole("region", { name: "Projects" });
  await expect(card.getByText("The local AI isn't running, so the plain commit")).toBeVisible();
  await expect(card.getByText("feat(brief): add deadlines")).toBeVisible();
  await card.getByRole("button", { name: "Save as note" }).click();
  await expect.poll(() => sent).toEqual([{ type: "save_review" }]);
  await expect(page.getByText("Your vault has no 04_Reviews folder.")).toBeVisible();
});
