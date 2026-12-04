/** The Developer page's repo status (ADR-0046), on this PC. */
import AxeBuilder from "@axe-core/playwright";
import { expect, test, type Page, type WebSocketRoute } from "@playwright/test";

const NOW = Math.floor(Date.now() / 1000);

const SESSION = {
  created_at: NOW,
  expires_at: NOW + 3600,
  idle_expires_at: NOW + 900,
  passkey_id: "0".repeat(32),
  passkey_label: "Test PC",
};

const STATUS = {
  projects: "C:\\Users\\you\\Documents\\git-project",
  enabled: true,
  vault: true,
  last: null,
};

function repo(name: string, extra: Record<string, unknown>) {
  return {
    note: `03_Projects/${name}.md`,
    name,
    repo: name,
    code: null,
    attention: false,
    branch: "main",
    default_branch: "main",
    detached: false,
    other_branch: false,
    upstream: true,
    ahead: 0,
    behind: 0,
    changed: 0,
    conflicts: 0,
    untracked: 0,
    stashes: 0,
    worktrees: 0,
    last_commit: "2026-12-03",
    ...extra,
  };
}

const CHECK = {
  checked_at: NOW,
  repos: [
    repo("Clean", {}),
    repo("Busy", {
      attention: true,
      branch: "feat/brief",
      other_branch: true,
      changed: 3,
      untracked: 1,
      ahead: 2,
      behind: 4,
      stashes: 1,
      worktrees: 2,
    }),
    repo("Lost", { code: "repo_not_found", branch: null, last_commit: null }),
  ],
  without_repo: 1,
  more: false,
};

const CARD = {
  type: "approval_needed",
  approval: {
    approval_id: "d".repeat(32),
    operation_hash: "e".repeat(64),
    agent_id: "developer",
    tool: "developer.repo_status",
    target: STATUS.projects,
    params: {},
    scope: "Check the state of each repository a note in 03_Projects names with its repo: line",
    data_read: "Through git, offline: the branch and counts",
    data_written_or_sent: "Nothing is written and nothing leaves the PC.",
    destination: "Only the Developer page that asked",
    expected_result: "Each repository's branch and counts",
    risks:
      "None: nothing is changed. Approve it on this PC; a phone can't approve repository checks.",
    risk_tier: "R0",
    reversible: true,
    created_at: NOW,
    expires_at: NOW + 300,
    provenance: { conversation_id: null, sources_read: [] },
  },
};

async function signedIn(page: Page, status: Record<string, unknown> = STATUS) {
  await page.route("**/api/auth/session", (route) => route.fulfill({ json: SESSION }));
  await page.route("**/api/approvals", (route) => route.fulfill({ json: [] }));
  await page.route("**/api/developer", (route) => route.fulfill({ json: status }));
}

async function fakeSocket(
  page: Page,
  answer: (frame: Record<string, unknown>, ws: WebSocketRoute) => void,
) {
  const sent: Record<string, unknown>[] = [];
  await page.routeWebSocket("**/api/developer/ws", (ws) => {
    ws.onMessage((message) => {
      const frame = JSON.parse(String(message)) as Record<string, unknown>;
      sent.push(frame);
      answer(frame, ws);
    });
  });
  return sent;
}

async function noAxeViolations(page: Page) {
  const results = await new AxeBuilder({ page })
    .withTags(["wcag2a", "wcag2aa", "wcag21a", "wcag21aa", "wcag22aa"])
    .analyze();
  expect(results.violations).toEqual([]);
}

test("without a projects folder the page says how to set one, and offers no check", async ({
  page,
}) => {
  await signedIn(page, { ...STATUS, projects: null });
  await page.goto("/developer/");
  await expect(page.getByText("No projects folder is set")).toBeVisible();
  await expect(page.getByText("uv run syrion projects set", { exact: false })).toBeVisible();
  await expect(page.getByRole("button", { name: "Check repositories" })).toHaveCount(0);
});

test("with Code projects off the page points to Settings", async ({ page }) => {
  await signedIn(page, { ...STATUS, enabled: false });
  await page.goto("/developer/");
  await expect(page.getByText("Code projects are switched off")).toBeVisible();
  await expect(page.getByRole("link", { name: "Settings → Sources" })).toHaveAttribute(
    "href",
    "/settings/",
  );
});

test("checking asks for approval, then lists the repos with the ones needing a look first", async ({
  page,
}) => {
  await signedIn(page);
  let socket: WebSocketRoute | null = null;
  const sent = await fakeSocket(page, (frame, ws) => {
    socket = ws;
    if (frame.type === "check") ws.send(JSON.stringify(CARD));
  });
  await page.goto("/developer/");
  await page.getByRole("button", { name: "Check repositories" }).click();
  await expect(page.getByRole("heading", { name: "Check your repositories?" })).toBeVisible();
  await expect(page.getByRole("button", { name: "Approve with passkey" })).toBeVisible();
  await expect(page.getByRole("button", { name: "Check repositories" })).toBeDisabled();
  expect(sent).toEqual([{ type: "check" }]); // the page can't name a folder or a command

  // As if the card was just approved.
  (socket as WebSocketRoute | null)?.send(
    JSON.stringify({
      type: "result",
      approval_id: "d".repeat(32),
      tool: "developer.repo_status",
      result: CHECK,
    }),
  );
  const results = page.getByRole("region", { name: /Checked at/ });
  await expect(results.getByRole("heading")).toContainText("1 repository needs a look");
  const items = results.getByRole("listitem");
  await expect(items).toHaveCount(3);
  await expect(items.nth(0)).toContainText("Lost");
  await expect(items.nth(0)).toContainText("No folder with that name");
  await expect(items.nth(1)).toContainText("Busy");
  await expect(items.nth(1)).toContainText("Needs a look");
  await expect(items.nth(1)).toContainText("feat/brief");
  await expect(items.nth(1)).toContainText("(not main)");
  await expect(items.nth(1)).toContainText(
    "3 changed files, 1 untracked file, 2 commits to push, 4 behind, 1 stash, 2 extra worktrees",
  );
  await expect(items.nth(2)).toContainText("Clean");
  await expect(items.nth(2)).toContainText("All clear");
  await expect(results).toContainText("1 project note has no repo: line");
  await expect(results).toContainText("as of your last fetch");
  await expect(page.getByRole("heading", { name: "Check your repositories?" })).toBeHidden();
  await expect(page.getByRole("button", { name: "Check again" })).toBeEnabled();
  await noAxeViolations(page);
});

test("today's last check shows on open, and a refusal is explained", async ({ page }) => {
  await signedIn(page, { ...STATUS, last: CHECK });
  await fakeSocket(page, (frame, ws) => {
    if (frame.type === "check")
      ws.send(JSON.stringify({ type: "refused", code: "code_off", detail: "switched off" }));
  });
  await page.goto("/developer/");
  await expect(page.getByRole("region", { name: /Checked at/ }).getByRole("listitem")).toHaveCount(
    3,
  );
  await page.getByRole("button", { name: "Check again" }).click();
  await expect(page.locator("main").getByRole("alert")).toHaveText(
    "Code projects are switched off in Settings → Sources.",
  );
});

test("a denied card says nothing was read", async ({ page }) => {
  await signedIn(page);
  await fakeSocket(page, (frame, ws) => {
    if (frame.type === "check") ws.send(JSON.stringify(CARD));
    if (frame.type === "cancel")
      ws.send(JSON.stringify({ type: "ended", approval_id: "d".repeat(32), status: "cancelled" }));
  });
  await page.goto("/developer/");
  await page.getByRole("button", { name: "Check repositories" }).click();
  await page.getByRole("button", { name: "Discard" }).click();
  await expect(page.locator("main").getByRole("alert")).toHaveText(
    "The request was discarded. Nothing was read.",
  );
  await expect(page.getByRole("heading", { name: "Check your repositories?" })).toBeHidden();
});
