/** The Tasks page (ADR-0047), on this PC. */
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

function note(name: string, tasks: [string, string | null][], extra: Record<string, unknown> = {}) {
  return {
    note: `03_Projects/${name}.md`,
    name,
    status: "active",
    next_heading: true,
    tasks: tasks.map(([text, due], index) => ({ index, text, due })),
    more: false,
    ...extra,
  };
}

const LIST = {
  today: "2026-12-04",
  loaded_at: NOW,
  notes: [
    note("Shop", [
      ["Photos for the drafts", null],
      ["Renew the domain before 2027-01-14", "2027-01-14"],
    ]),
    note("Site", [
      ["Pay the invoice by 2026-12-01", "2026-12-01"],
      ["Call the printer 2026-12-08", "2026-12-08"],
    ]),
    note("Quiet", []),
    note("Loose", [], { next_heading: false }),
  ],
  more: false,
};

const STATUS = { vault: true, last: null };

function card(tool: string, scope: string) {
  return {
    type: "approval_needed",
    approval: {
      approval_id: "d".repeat(32),
      operation_hash: "e".repeat(64),
      agent_id: "productivity",
      tool,
      target: "C:\\Vault\\03_Projects",
      params: {},
      scope,
      data_read: "Each note's Next items",
      data_written_or_sent: "Nothing is written and nothing leaves the PC.",
      destination: "Only the Tasks page that asked",
      expected_result: "Each project's open Next items",
      risks: "None: nothing is changed. Approve it on this PC; a phone can't approve task changes.",
      risk_tier: tool === "obsidian.edit_note" ? "R1" : "R0",
      reversible: true,
      created_at: NOW,
      expires_at: NOW + 300,
      provenance: { conversation_id: null, sources_read: [] },
    },
  };
}

async function signedIn(page: Page, status: Record<string, unknown> = STATUS) {
  await page.route("**/api/auth/session", (route) => route.fulfill({ json: SESSION }));
  await page.route("**/api/approvals", (route) => route.fulfill({ json: [] }));
  await page.route("**/api/tasks", (route) => route.fulfill({ json: status }));
}

async function fakeSocket(
  page: Page,
  answer: (frame: Record<string, unknown>, ws: WebSocketRoute) => void,
) {
  const sent: Record<string, unknown>[] = [];
  await page.routeWebSocket("**/api/tasks/ws", (ws) => {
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

test("without a vault the page says how to set one, and offers no load", async ({ page }) => {
  await signedIn(page, { vault: false, last: null });
  await page.goto("/tasks/");
  await expect(page.getByText("The vault is off")).toBeVisible();
  await expect(page.getByRole("link", { name: "Settings → Sources" })).toHaveAttribute(
    "href",
    "/settings/",
  );
  await expect(page.getByRole("button", { name: "Load tasks" })).toHaveCount(0);
});

test("loading asks for approval, then shows dated items first and each project's list", async ({
  page,
}) => {
  await signedIn(page);
  let socket: WebSocketRoute | null = null;
  const sent = await fakeSocket(page, (frame, ws) => {
    socket = ws;
    if (frame.type === "read")
      ws.send(JSON.stringify(card("productivity.read_tasks", "Gather the Next lists")));
  });
  await page.goto("/tasks/");
  await page.getByRole("button", { name: "Load tasks" }).click();
  await expect(page.getByRole("heading", { name: "Read your project tasks?" })).toBeVisible();
  await expect(page.getByRole("button", { name: "Load tasks" })).toBeDisabled();
  expect(sent).toEqual([{ type: "read" }]); // the page can't name a folder

  (socket as WebSocketRoute | null)?.send(
    JSON.stringify({
      type: "result",
      approval_id: "d".repeat(32),
      tool: "productivity.read_tasks",
      result: LIST,
    }),
  );
  await expect(page.getByText("4 open items in 2 projects")).toBeVisible();
  const dated = page.getByRole("region", { name: "With a date" }).getByRole("listitem");
  await expect(dated).toHaveCount(3);
  await expect(dated.nth(0)).toContainText("Overdue · 2026-12-01");
  await expect(dated.nth(0)).toContainText("Pay the invoice");
  await expect(dated.nth(1)).toContainText("Due 2026-12-08");
  await expect(dated.nth(2)).toContainText("Renew the domain");
  const shop = page.getByRole("region", { name: "Shop" });
  await expect(shop.getByRole("listitem")).toHaveCount(2);
  await expect(page.getByText("Nothing next in: Quiet.")).toBeVisible();
  await expect(page.getByText("No Next heading in: Loose.")).toBeVisible();
  await expect(page.getByRole("button", { name: "Load again" })).toBeEnabled();
  await noAxeViolations(page);
});

test("mark done sends only the note and the item's place, then shows the new list", async ({
  page,
}) => {
  await signedIn(page, { ...STATUS, last: LIST });
  let socket: WebSocketRoute | null = null;
  const sent = await fakeSocket(page, (frame, ws) => {
    socket = ws;
    if (frame.type === "done")
      ws.send(
        JSON.stringify(card("obsidian.edit_note", "Mark done in Shop: Photos for the drafts")),
      );
  });
  await page.goto("/tasks/");
  await page.getByRole("button", { name: "Mark done: Photos for the drafts" }).click();
  await expect(page.getByRole("heading", { name: "Mark this item done?" })).toBeVisible();
  await expect(page.getByText("Mark done in Shop: Photos for the drafts")).toBeAttached();
  await expect(
    page.getByRole("button", { name: "Mark done: Renew the domain before 2027-01-14" }),
  ).toBeDisabled();
  expect(sent).toEqual([{ type: "done", path: "03_Projects/Shop.md", index: 0 }]);

  const after = {
    ...LIST,
    notes: [
      note("Shop", [["Renew the domain before 2027-01-14", "2027-01-14"]]),
      ...LIST.notes.slice(1),
    ],
  };
  const ws = socket as WebSocketRoute | null;
  ws?.send(
    JSON.stringify({
      type: "result",
      approval_id: "d".repeat(32),
      tool: "obsidian.edit_note",
      result: { note: "03_Projects/Shop.md" },
    }),
  );
  ws?.send(JSON.stringify({ type: "tasks", tasks: after }));
  await expect(page.locator("main").getByRole("alert")).toContainText("Marked done");
  await expect(page.getByRole("region", { name: "Shop" }).getByRole("listitem")).toHaveCount(1);
  await expect(page.getByRole("button", { name: "Mark done: Photos for the drafts" })).toHaveCount(
    0,
  );
});

test("a note changed since the load is explained", async ({ page }) => {
  await signedIn(page, { ...STATUS, last: LIST });
  await fakeSocket(page, (frame, ws) => {
    if (frame.type === "done")
      ws.send(JSON.stringify({ type: "refused", code: "changed", detail: "" }));
  });
  await page.goto("/tasks/");
  await page.getByRole("button", { name: "Mark done: Photos for the drafts" }).click();
  await expect(page.locator("main").getByRole("alert")).toContainText(
    "The note changed since you loaded it",
  );
});

test("a discarded card says nothing was changed", async ({ page }) => {
  await signedIn(page);
  await fakeSocket(page, (frame, ws) => {
    if (frame.type === "read")
      ws.send(JSON.stringify(card("productivity.read_tasks", "Gather the Next lists")));
    if (frame.type === "cancel")
      ws.send(JSON.stringify({ type: "ended", approval_id: "d".repeat(32), status: "cancelled" }));
  });
  await page.goto("/tasks/");
  await page.getByRole("button", { name: "Load tasks" }).click();
  await page.getByRole("button", { name: "Discard" }).click();
  await expect(page.locator("main").getByRole("alert")).toHaveText(
    "The request was discarded. Nothing was read or changed.",
  );
});
