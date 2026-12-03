/** Sorting the phone inbox on the Notes page (ADR-0038). */
import AxeBuilder from "@axe-core/playwright";
import { expect, test, type Page, type WebSocketRoute } from "@playwright/test";

const NOW = Math.floor(Date.now() / 1000);
const VAULT = "C:\\Vault";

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
    data_read: "The names and first 1,000 characters of up to 15 notes.",
    data_written_or_sent: "Nothing is written or moved.",
    destination: "The local model on this PC",
    expected_result: "A suggested folder for each note.",
    risks: "Approve this only on the PC.",
    risk_tier: tool === "obsidian.read_inbox" ? "R0" : "R1",
    reversible: true,
    created_at: NOW,
    expires_at: NOW + 300,
    provenance: { conversation_id: null, sources_read: [] },
  };
}

const READ = approval("r", "obsidian.read_inbox", `${VAULT}\\00_Inbox\\Mobile`, {});
const SORT = {
  day: "2026-12-03",
  folders: ["01_Daily", "02_Areas/Career", "03_Projects", "04_Resources"],
  fallback: null as string | null,
  suggestions: [
    { path: "00_Inbox/Mobile/call.md", name: "call", folder: "02_Areas/Career", by: "model" },
    { path: "00_Inbox/Mobile/idea.md", name: "idea", folder: null, by: "none" },
    { path: "00_Inbox/Mobile/link.md", name: "link", folder: "04_Resources", by: "rules" },
  ],
};

type Frame = { type: string; [key: string]: unknown };

async function signedIn(page: Page, sort: typeof SORT | null = null) {
  await page.route("**/api/auth/session", (route) => route.fulfill({ json: SESSION }));
  await page.route("**/api/approvals", (route) => route.fulfill({ json: [] }));
  await page.route("**/api/notes", (route) =>
    route.fulfill({
      json: { vault: VAULT, enabled: true, projects: null, code_enabled: false, sort },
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

/** A vault path as Windows writes it: C:\Vault\00_Inbox\Mobile\call.md */
function win(path: string): string {
  return [VAULT, ...path.split("/")].join("\\");
}

function moveCards(moves: { path: string; to: string }[]) {
  return moves.map((move, i) =>
    approval(String(i), "obsidian.move_note", win(move.path), { to: win(move.to) }),
  );
}

test("sort the phone inbox: one card to read, then a move card per note", async ({ page }) => {
  await signedIn(page);
  let socket: WebSocketRoute | null = null;
  const sent = await fakeSocket(page, (frame, ws) => {
    socket = ws;
    if (frame.type === "sort") ws.send(JSON.stringify({ type: "approval_needed", approval: READ }));
    if (frame.type === "moves") {
      const approvals = moveCards(frame.moves as { path: string; to: string }[]);
      ws.send(JSON.stringify({ type: "batch", approvals, refused: [] }));
    }
    if (frame.type === "cancel")
      ws.send(
        JSON.stringify({ type: "ended", approval_id: frame.approval_id, status: "cancelled" }),
      );
  });
  await page.goto("/notes/");
  const inbox = page.getByRole("region", { name: "Phone inbox" });
  await inbox.getByRole("button", { name: "Sort phone inbox" }).click();
  await expect(page.getByRole("heading", { name: "Read the phone inbox?" })).toBeVisible();
  expect(sent).toEqual([{ type: "sort" }]);

  // Approved (as if just now): the result names the notes, then the suggestions follow.
  const server = () => socket as WebSocketRoute | null;
  const notes = SORT.suggestions.map((s) => ({ path: s.path, name: s.name }));
  server()?.send(
    JSON.stringify({
      type: "result",
      approval_id: READ.approval_id,
      tool: "obsidian.read_inbox",
      result: {
        folder: "00_Inbox/Mobile",
        notes,
        skipped: 1,
        more: false,
        folders: SORT.folders,
        folders_more: false,
      },
    }),
  );
  await expect(page.getByText("1 note skipped (RESTRICTED)")).toBeVisible();
  server()?.send(JSON.stringify({ type: "sorting" }));
  await expect(page.getByText("Suggesting a folder for each note")).toBeVisible();
  server()?.send(JSON.stringify({ type: "suggestions", sort: SORT }));
  await expect(page.getByRole("heading", { name: "Read the phone inbox?" })).toBeHidden();

  const list = inbox.getByRole("list", { name: "Suggested folders" });
  await expect(list.getByRole("listitem")).toHaveCount(3);
  await expect(list.getByRole("listitem").filter({ hasText: "call" })).toContainText("local model");
  await expect(list.getByRole("listitem").filter({ hasText: "link" })).toContainText("word rules");
  await expect(inbox.getByLabel("Folder for idea")).toHaveValue("");
  await expect(inbox.getByLabel("Folder for call")).toHaveValue("02_Areas/Career");
  await inbox.getByLabel("Folder for idea").selectOption("03_Projects");
  await inbox.getByLabel("Folder for link").selectOption("");
  await inbox.getByRole("button", { name: "Send 2 move cards" }).click();
  await expect.poll(() => sent.length).toBe(2);
  expect(sent[1]).toEqual({
    type: "moves",
    moves: [
      { path: "00_Inbox/Mobile/call.md", to: "02_Areas/Career/call.md" },
      { path: "00_Inbox/Mobile/idea.md", to: "03_Projects/idea.md" },
    ],
  });

  const batch = page.getByRole("region", { name: "Move these 2 notes?" });
  await expect(batch).toBeVisible();
  await expect(batch.getByText("00_Inbox/Mobile/call.md → 02_Areas/Career/call.md")).toBeVisible();
  await expect(batch.getByRole("button", { name: "Approve 2 with passkey" })).toBeVisible();
  await expect(inbox.getByRole("button", { name: "Sort phone inbox" })).toBeDisabled();
  await batch.getByRole("checkbox").first().uncheck();
  await expect(batch.getByRole("button", { name: "Approve 1 with passkey" })).toBeVisible();

  // One card discarded on its own; the other stays.
  await batch.getByRole("button", { name: "Discard the move of idea.md" }).click();
  await expect.poll(() => sent.length).toBe(3);
  expect(sent[2]).toEqual({ type: "cancel", approval_id: "1".repeat(32) });
  await expect(page.getByRole("region", { name: "Move this note?" })).toBeVisible();

  // Once the other card's move runs, that note leaves the suggestions and the batch is gone.
  server()?.send(
    JSON.stringify({
      type: "result",
      approval_id: "0".repeat(32),
      tool: "obsidian.move_note",
      result: { from: "00_Inbox/Mobile/call.md", to: "02_Areas/Career/call.md" },
    }),
  );
  await expect(page.getByRole("region", { name: "Move this note?" })).toBeHidden();
  await expect(list.getByRole("listitem")).toHaveCount(2);
  await expect(inbox.getByRole("button", { name: "Sort phone inbox" })).toBeEnabled();

  const results = await new AxeBuilder({ page }).analyze();
  expect(results.violations).toEqual([]);
});

test("today's suggestions come back with the page, and the rules fallback says so", async ({
  page,
}) => {
  await signedIn(page, { ...SORT, fallback: "unavailable" });
  await page.goto("/notes/");
  const inbox = page.getByRole("region", { name: "Phone inbox" });
  await expect(inbox.getByText("The local AI isn't running, so simple word rules")).toBeVisible();
  await expect(inbox.getByLabel("Folder for call")).toHaveValue("02_Areas/Career");
  await expect(inbox.getByRole("button", { name: "Send 2 move cards" })).toBeEnabled();
});

test("moves refused before a card are named", async ({ page }) => {
  await signedIn(page, SORT);
  await fakeSocket(page, (frame, ws) => {
    if (frame.type !== "moves") return;
    const [first, second] = frame.moves as { path: string; to: string }[];
    if (!first || !second) return;
    ws.send(
      JSON.stringify({
        type: "batch",
        approvals: moveCards([first]),
        refused: [{ path: second.path, code: "exists" }],
      }),
    );
  });
  await page.goto("/notes/");
  await page.getByRole("button", { name: "Send 2 move cards" }).click();
  await expect(page.getByText("Not sent: link.md: Something already has that name.")).toBeVisible();
  await expect(page.getByRole("region", { name: "Move this note?" })).toBeVisible();
});
