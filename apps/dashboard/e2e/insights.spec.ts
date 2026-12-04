/** The Insights page (ADR-0049), on this PC. */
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

const EMPTY = {
  week: "2026-W49",
  since: NOW - 7 * 86_400,
  sites: [],
  models: [],
  agents: [],
  tasks_done: 0,
  applications: null,
  follow_ups: 0,
  projects: null,
};

const FULL = {
  ...EMPTY,
  sites: [
    {
      url: "https://example.com",
      enabled: true,
      checks: 4,
      up: 3,
      avg_ms: 200,
      state: "up",
      cert_days: 60,
    },
  ],
  models: [
    {
      provider: "groq",
      model: "openai/gpt-oss-120b",
      cloud: true,
      requests: 2,
      errors: 1,
      tokens: 1300,
      charged_micro_usd: 0,
    },
    {
      provider: "ollama",
      model: "gemma3:4b",
      cloud: false,
      requests: 1,
      errors: 0,
      tokens: 15,
      charged_micro_usd: 0,
    },
  ],
  agents: [{ agent: "productivity", proposed: 3, executed: 2, denied: 1, failed: 0 }],
  tasks_done: 2,
  applications: { applied: 2, interview: 1, offer: 0, rejected: 0, withdrawn: 0, other: 0 },
  follow_ups: 1,
  projects: [
    { name: "Syrion", commits: 12, more: true, read: true },
    { name: "Garden", commits: 0, more: false, read: false },
  ],
};

const CARD = {
  type: "approval_needed",
  approval: {
    approval_id: "d".repeat(32),
    operation_hash: "e".repeat(64),
    agent_id: "insights",
    tool: "obsidian.create_note",
    target: "C:\\Vault\\04_Reviews\\2026-W49 Insights.md",
    params: { text: "# Insights 2026-W49" },
    scope: "Save this week's insights: a new note 04_Reviews/2026-W49 Insights.md",
    data_read: "Syrion's own records",
    data_written_or_sent: "A new note in your vault",
    destination: "04_Reviews/2026-W49 Insights.md in your vault",
    expected_result: "New insights note",
    risks: "None beyond the new note.",
    risk_tier: "R1",
    reversible: true,
    created_at: NOW,
    expires_at: NOW + 300,
    provenance: { conversation_id: null, sources_read: [] },
  },
};

async function signedIn(page: Page, insights: Record<string, unknown>, vault = true) {
  await page.route("**/api/auth/session", (route) => route.fulfill({ json: SESSION }));
  await page.route("**/api/approvals", (route) => route.fulfill({ json: [] }));
  await page.route("**/api/insights", (route) => route.fulfill({ json: { vault, insights } }));
}

async function fakeSocket(
  page: Page,
  answer: (frame: Record<string, unknown>, ws: WebSocketRoute) => void,
) {
  const sent: Record<string, unknown>[] = [];
  await page.routeWebSocket("**/api/insights/ws", (ws) => {
    ws.onMessage((message) => {
      const frame = JSON.parse(String(message)) as Record<string, unknown>;
      sent.push(frame);
      answer(frame, ws);
    });
  });
  return sent;
}

test("the week's numbers, in tables, with no card", async ({ page }) => {
  await signedIn(page, FULL);
  await page.goto("/insights/");
  const sites = page.getByRole("region", { name: "Websites" });
  await expect(sites).toContainText("example.com");
  await expect(sites).toContainText("75% (3 of 4)");
  await expect(sites).toContainText("200 ms");
  await expect(sites).toContainText("60 days");
  const applications = page.getByRole("region", { name: "Applications" });
  await expect(applications).toContainText("Applied: 2");
  await expect(applications).toContainText("Interview: 1");
  await expect(applications).toContainText("1 to follow up");
  const work = page.getByRole("region", { name: "Work" });
  await expect(work).toContainText("Tasks marked done in Syrion: 2");
  await expect(work.getByRole("row", { name: /Syrion 12\+/ })).toBeVisible();
  await expect(work.getByRole("row", { name: /Garden not read/ })).toBeVisible();
  const agents = page.getByRole("region", { name: "Cards by agent" });
  await expect(agents.getByRole("row", { name: "Productivity 3 2 1 0" })).toBeVisible();
  const models = page.getByRole("region", { name: "Models" });
  await expect(
    models.getByRole("row", { name: /openai\/gpt-oss-120b Cloud, groq 2 1/ }),
  ).toBeVisible();
  await expect(models.getByRole("row", { name: /gemma3:4b This PC 1 0 15 -/ })).toBeVisible();
  await expect(page.getByRole("heading", { name: "Save this week's insights?" })).toHaveCount(0);

  const results = await new AxeBuilder({ page })
    .withTags(["wcag2a", "wcag2aa", "wcag21a", "wcag21aa", "wcag22aa"])
    .analyze();
  expect(results.violations).toEqual([]);
});

test("with nothing yet, each section says where its numbers come from", async ({ page }) => {
  await signedIn(page, EMPTY, false);
  await page.goto("/insights/");
  await expect(page.getByText("No sites are watched.")).toBeVisible();
  await expect(
    page.getByRole("link", { name: "Applications", exact: true }).last(),
  ).toHaveAttribute("href", "/applications/");
  await expect(page.getByText("No cards in the last 7 days.")).toBeVisible();
  await expect(page.getByText("No model requests in the last 7 days.")).toBeVisible();
  await expect(page.getByRole("button", { name: "Save as note" })).toBeDisabled();
  await expect(page.getByText("Saving needs the vault")).toBeVisible();
});

test("Save as note sends only the request, then shows the card and the result", async ({
  page,
}) => {
  await signedIn(page, FULL);
  let socket: WebSocketRoute | null = null;
  const sent = await fakeSocket(page, (frame, ws) => {
    socket = ws;
    if (frame.type === "save") ws.send(JSON.stringify(CARD));
  });
  await page.goto("/insights/");
  await page.getByRole("button", { name: "Save as note" }).click();
  await expect(page.getByRole("heading", { name: "Save this week's insights?" })).toBeVisible();
  await expect(page.getByText(/a new note 04_Reviews\/2026-W49 Insights\.md/)).toBeAttached();
  expect(sent).toEqual([{ type: "save" }]);
  await expect(page.getByRole("button", { name: "Save as note" })).toBeDisabled();

  (socket as WebSocketRoute | null)?.send(
    JSON.stringify({
      type: "result",
      approval_id: "d".repeat(32),
      tool: "obsidian.create_note",
      result: {},
    }),
  );
  await expect(page.getByText("Saved. This week's note is in 04_Reviews.")).toBeVisible();
  await expect(page.getByRole("heading", { name: "Save this week's insights?" })).toHaveCount(0);
});

test("a missing 04_Reviews folder or this week's note already there is explained", async ({
  page,
}) => {
  await signedIn(page, FULL);
  let next = "no_reviews_folder";
  await fakeSocket(page, (frame, ws) => {
    if (frame.type === "save") ws.send(JSON.stringify({ type: "refused", code: next, detail: "" }));
  });
  await page.goto("/insights/");
  await page.getByRole("button", { name: "Save as note" }).click();
  await expect(page.getByText(/Your vault has no 04_Reviews folder/)).toBeVisible();
  next = "exists";
  await page.getByRole("button", { name: "Save as note" }).click();
  await expect(page.getByText(/already in 04_Reviews. Nothing was overwritten/)).toBeVisible();
});
