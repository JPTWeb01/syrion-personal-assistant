import AxeBuilder from "@axe-core/playwright";
import { expect, test, type Page, type WebSocketRoute } from "@playwright/test";

const NOW = Math.floor(Date.now() / 1000);
const FOLDER = "02_Areas/Career/Applications";

const SESSION = {
  created_at: NOW,
  expires_at: NOW + 3600,
  idle_expires_at: NOW + 900,
  passkey_id: "0".repeat(32),
  passkey_label: "Test PC",
};

const STATUS = {
  vault: true,
  enabled: true,
  folder: FOLDER,
  folder_ready: true,
  statuses: ["applied", "interview", "offer", "rejected", "withdrawn"],
  follow_up_days: 14,
  applications: null,
  more: false,
};

const ITEMS = [
  {
    path: `${FOLDER}/Globex - Data Engineer.md`,
    company: "Globex",
    role: "Data Engineer",
    status: "interview",
    applied: "2026-11-28",
    updated: "2026-12-01",
    link: null,
    job_id: "",
    follow_up: false,
  },
  {
    path: `${FOLDER}/Acme - Python Developer.md`,
    company: "Acme",
    role: "Python Developer",
    status: "applied",
    applied: "2026-11-10",
    updated: "2026-11-10",
    link: "https://jobs.example/1",
    job_id: "job-1",
    follow_up: true,
  },
];

function card(tool: string, id: string) {
  return {
    type: "approval_needed",
    approval: {
      approval_id: id.repeat(32),
      operation_hash: "e".repeat(64),
      agent_id: "career",
      tool,
      target: `C:\Vault\${FOLDER}`,
      params: {},
      scope: "Read your job applications",
      data_read: "The notes directly in the folder",
      data_written_or_sent: "Nothing is written. Nothing leaves the PC.",
      destination: "Only the Applications page that asked, on this PC",
      expected_result: "Your applications",
      risks: "None. Approve it on this PC; a phone can't approve career changes.",
      risk_tier: tool === "career.read_applications" ? "R0" : "R1",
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
  await page.route("**/api/career", (route) => route.fulfill({ json: status }));
}

async function fakeSocket(
  page: Page,
  answer: (frame: Record<string, unknown>, ws: WebSocketRoute) => void,
) {
  const sent: Record<string, unknown>[] = [];
  await page.routeWebSocket("**/api/career/ws", (ws) => {
    ws.onMessage((message) => {
      const frame = JSON.parse(String(message)) as Record<string, unknown>;
      sent.push(frame);
      answer(frame, ws);
    });
  });
  return sent;
}

test("without the folder the page says how to make it, and makes nothing", async ({ page }) => {
  await signedIn(page, { ...STATUS, folder_ready: false });
  await page.goto("/applications/");
  await expect(page.getByText("Create the folder first")).toBeVisible();
  await expect(page.getByText("it never makes folders", { exact: false })).toBeVisible();
  await expect(page.getByRole("button", { name: "Load your applications" })).toHaveCount(0);
});

test("loading asks for approval, then lists them with a Follow up? tag", async ({ page }) => {
  await signedIn(page);
  let socket: WebSocketRoute | null = null;
  const sent = await fakeSocket(page, (frame, ws) => {
    socket = ws;
    if (frame.type === "read") ws.send(JSON.stringify(card("career.read_applications", "r")));
    if (frame.type === "status") ws.send(JSON.stringify(card("obsidian.edit_note", "s")));
  });
  await page.goto("/applications/");
  await page.getByRole("button", { name: "Load your applications" }).click();
  await expect(page.getByRole("heading", { name: "Read your applications?" })).toBeVisible();
  await expect(page.getByRole("button", { name: "Approve with passkey" })).toBeVisible();
  expect(sent).toEqual([{ type: "read" }]);

  // As if the card was just approved: the runtime sends the list, with no note text in it.
  (socket as WebSocketRoute | null)?.send(
    JSON.stringify({
      type: "result",
      approval_id: "r".repeat(32),
      tool: "career.read_applications",
      result: { applications: ITEMS, more: false },
    }),
  );
  const list = page.getByRole("region", { name: "Your applications" });
  await expect(list.getByText("Python Developer at Acme")).toBeVisible();
  await expect(list.getByText("Data Engineer at Globex")).toBeVisible();
  await expect(list.getByText("Follow up?", { exact: true })).toHaveCount(1);
  await expect(list.getByText("1 still at applied after 14 days", { exact: false })).toBeVisible();
  const posting = list.getByRole("link", { name: "Open the posting" });
  await expect(posting).toHaveAttribute("href", "https://jobs.example/1");
  await expect(posting).toHaveAttribute("rel", /noopener/);
  await expect(page.getByRole("heading", { name: "Read your applications?" })).toBeHidden();

  // A status change names the note and the status; the runtime builds the edit itself.
  await list.getByLabel("New status for Python Developer at Acme").selectOption("interview");
  await list.getByRole("button", { name: "Change the status of Python Developer at Acme" }).click();
  await expect(page.getByRole("heading", { name: "Change this status?" })).toBeVisible();
  expect(sent.at(-1)).toEqual({ type: "status", path: ITEMS[1]?.path, status: "interview" });

  const results = await new AxeBuilder({ page })
    .withTags(["wcag2a", "wcag2aa", "wcag21a", "wcag21aa", "wcag22aa"])
    .analyze();
  expect(results.violations).toEqual([]);
});

test("the form logs an application, and a duplicate is explained", async ({ page }) => {
  await signedIn(page);
  const sent = await fakeSocket(page, (frame, ws) => {
    if (frame.type === "log" && frame.company === "Initech")
      ws.send(JSON.stringify(card("obsidian.create_note", "c")));
    if (frame.type === "cancel")
      ws.send(JSON.stringify({ type: "ended", approval_id: "c".repeat(32), status: "cancelled" }));
    if (frame.type === "log" && frame.company === "Acme")
      ws.send(JSON.stringify({ type: "refused", code: "exists", detail: "a note is there" }));
  });
  await page.goto("/applications/");
  const form = page.getByRole("form", { name: "Log an application" });
  await form.getByLabel("Company").fill("Initech");
  await form.getByLabel("Role").fill("Backend Developer");
  await form.getByLabel("Link (optional)").fill("https://jobs.example/9");
  await form.getByLabel("Applied on").fill("2026-12-01");
  await form.getByRole("button", { name: "Log it" }).click();
  await expect(page.getByRole("heading", { name: "Log this application?" })).toBeVisible();
  expect(sent.at(-1)).toEqual({
    type: "log",
    company: "Initech",
    role: "Backend Developer",
    applied: "2026-12-01",
    link: "https://jobs.example/9",
  });
  await page.getByRole("button", { name: "Discard" }).click();
  expect(sent.at(-1)).toEqual({ type: "cancel" });

  await form.getByLabel("Company").fill("Acme");
  await form.getByLabel("Role").fill("Python Developer");
  await form.getByRole("button", { name: "Log it" }).click();
  await expect(
    page.getByText("This application is already logged", { exact: false }),
  ).toBeVisible();
});
