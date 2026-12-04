/** The Research page (ADR-0048), on this PC. */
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

const QUESTION = "How do I brown the garlic?";

const ANSWER = {
  question: QUESTION,
  asked_at: NOW,
  answer: "Brown it first, on low heat [1].",
  sources: [
    {
      n: 1,
      source: "vault",
      path: "Recipes/Adobo.md",
      heading: "Recipes/Adobo.md - Tips",
      excerpt: "Brown the garlic first, on low heat, until golden.",
    },
  ],
  note: null,
  fallback: null,
  cloud: null,
};

const STATUS = { vault: true, search: true, last: null };

function model(name: string, provider: string, trains: boolean) {
  return {
    name,
    provider,
    cloud: true,
    default: false,
    fits: true,
    free_tier_trains: trains,
    installed: null,
    loaded: false,
    reason: "",
    role: "chat",
    switched_off: false,
  };
}

const SYSTEM = {
  taken_at: NOW,
  cpu: { available: true, reason: null, percent: 10, cores: 16 },
  memory: { available: true, reason: null, total_bytes: 1, available_bytes: 1 },
  disk: { available: true, reason: null, total_bytes: 1, free_bytes: 1 },
  gpu: { available: false, reason: "none", devices: [] },
  ollama: { reachable: true, version: "0.40.16", detail: null, loaded: [] },
  models: [
    { ...model("gemma3:4b", "ollama", false), cloud: false },
    model("openai/gpt-oss-120b", "groq", false),
    model("gemini-2.5-flash", "gemini", true),
  ],
};

function card(tool: string, scope: string) {
  return {
    type: "approval_needed",
    approval: {
      approval_id: "d".repeat(32),
      operation_hash: "e".repeat(64),
      agent_id: "research",
      tool,
      target: tool === "cloud.chat" ? "groq" : "C:\\Vault\\04_Resources\\Research",
      params: {},
      scope,
      data_read: "Your question",
      data_written_or_sent: "Your question, to the cloud",
      destination: "groq",
      expected_result: "An answer",
      risks: "The provider sees the question.",
      risk_tier: tool === "cloud.chat" ? "R2" : "R1",
      reversible: tool !== "cloud.chat",
      created_at: NOW,
      expires_at: NOW + 300,
      provenance: { conversation_id: null, sources_read: [] },
    },
  };
}

async function signedIn(page: Page, status: Record<string, unknown> = STATUS) {
  await page.route("**/api/auth/session", (route) => route.fulfill({ json: SESSION }));
  await page.route("**/api/approvals", (route) => route.fulfill({ json: [] }));
  await page.route("**/api/system/status", (route) => route.fulfill({ json: SYSTEM }));
  await page.route("**/api/research", (route) => route.fulfill({ json: status }));
}

async function fakeSocket(
  page: Page,
  answer: (frame: Record<string, unknown>, ws: WebSocketRoute) => void,
) {
  const sent: Record<string, unknown>[] = [];
  await page.routeWebSocket("**/api/research/ws", (ws) => {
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

async function askIt(page: Page) {
  await page.getByLabel("Question").fill(QUESTION);
  await page.getByRole("button", { name: "Ask", exact: true }).click();
}

test("asking shows the local answer and its sources, with no card", async ({ page }) => {
  await signedIn(page);
  const sent = await fakeSocket(page, (frame, ws) => {
    if (frame.type === "ask") ws.send(JSON.stringify({ type: "answer", research: ANSWER }));
  });
  await page.goto("/research/");
  await expect(page.getByRole("button", { name: "Ask", exact: true })).toBeDisabled();
  await askIt(page);
  const answer = page.getByRole("region", { name: QUESTION });
  await expect(answer).toContainText("From your notes");
  await expect(answer).toContainText("Brown it first, on low heat [1].");
  await expect(answer).toContainText("[1] Note: Recipes/Adobo.md - Tips");
  await expect(answer).not.toContainText("until golden"); // the excerpt only when no answer
  expect(sent).toEqual([{ type: "ask", question: QUESTION }]);
  await noAxeViolations(page);
});

test("without the local model the passages are shown and the page says why", async ({ page }) => {
  await signedIn(page, {
    ...STATUS,
    last: { ...ANSWER, answer: "", fallback: "model_missing" },
  });
  await page.goto("/research/");
  const answer = page.getByRole("region", { name: QUESTION });
  await expect(answer).toContainText("gemma3:4b isn't installed");
  await expect(answer).toContainText("until golden");
});

test("with Chat search off the page says where to turn it on", async ({ page }) => {
  await signedIn(page, { ...STATUS, search: false });
  await page.goto("/research/");
  await expect(page.getByText("Chat search is off")).toBeVisible();
  await expect(page.getByRole("link", { name: "Settings → Chat search" })).toHaveAttribute(
    "href",
    "/settings/",
  );
});

test("the cloud gets only the question, after a card, and a model that trains needs the tick", async ({
  page,
}) => {
  await signedIn(page, { ...STATUS, last: ANSWER });
  let socket: WebSocketRoute | null = null;
  const sent = await fakeSocket(page, (frame, ws) => {
    socket = ws;
    if (frame.type === "cloud")
      ws.send(JSON.stringify(card("cloud.chat", "Send your question to openai/gpt-oss-120b")));
  });
  await page.goto("/research/");
  const ask = page.getByRole("button", { name: "Ask the cloud" });
  await page.getByLabel("Cloud model").selectOption("gemini-2.5-flash");
  await expect(ask).toBeDisabled();
  await page.getByLabel(/This question contains nothing private/).check();
  await expect(ask).toBeEnabled();
  await page.getByLabel(/This question contains nothing private/).uncheck();
  await page.getByLabel("Cloud model").selectOption("openai/gpt-oss-120b");
  await ask.click();
  await expect(
    page.getByRole("heading", { name: "Send your question to the cloud?" }),
  ).toBeVisible();
  expect(sent).toEqual([{ type: "cloud", model: "openai/gpt-oss-120b", public: false }]);

  (socket as WebSocketRoute | null)?.send(
    JSON.stringify({
      type: "result",
      approval_id: "d".repeat(32),
      tool: "cloud.chat",
      result: {
        research: {
          ...ANSWER,
          cloud: { model: "openai/gpt-oss-120b", text: "Low heat, keep stirring.", code: null },
        },
      },
    }),
  );
  const answer = page.getByRole("region", { name: QUESTION });
  await expect(answer).toContainText("From openai/gpt-oss-120b");
  await expect(answer).toContainText("Low heat, keep stirring.");
  await expect(answer).toContainText("not a live web search");
});

test("saving asks for approval and says where the note went", async ({ page }) => {
  await signedIn(page, { ...STATUS, last: ANSWER });
  let socket: WebSocketRoute | null = null;
  const sent = await fakeSocket(page, (frame, ws) => {
    socket = ws;
    if (frame.type === "save")
      ws.send(
        JSON.stringify(
          card("obsidian.create_note", "Save your research: a new note 04_Resources/Research/x.md"),
        ),
      );
  });
  await page.goto("/research/");
  await page.getByRole("button", { name: "Save as note" }).click();
  await expect(page.getByRole("heading", { name: "Save this research?" })).toBeVisible();
  await expect(page.getByRole("button", { name: "Save as note" })).toBeDisabled();
  expect(sent).toEqual([{ type: "save" }]); // never the text: the runtime writes the note
  (socket as WebSocketRoute | null)?.send(
    JSON.stringify({
      type: "result",
      approval_id: "d".repeat(32),
      tool: "obsidian.create_note",
      result: { note: "04_Resources/Research/x.md" },
    }),
  );
  await expect(page.locator("main").getByRole("alert")).toContainText("Saved.");
});

test("a missing Research folder is explained", async ({ page }) => {
  await signedIn(page, { ...STATUS, last: ANSWER });
  await fakeSocket(page, (frame, ws) => {
    if (frame.type === "save")
      ws.send(JSON.stringify({ type: "refused", code: "no_research_folder", detail: "" }));
  });
  await page.goto("/research/");
  await page.getByRole("button", { name: "Save as note" }).click();
  await expect(page.locator("main").getByRole("alert")).toContainText(
    "Create it in Obsidian, then save again",
  );
});
