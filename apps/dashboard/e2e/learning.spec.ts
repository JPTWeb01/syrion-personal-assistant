/** The Learning page (ADR-0050), on this PC. */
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

function plan(name: string, steps: [string, string, boolean][]) {
  return {
    note: `02_Areas/Career/Study/${name}.md`,
    name: `Study plan ${name}`,
    done: steps.filter(([, , done]) => done).length,
    total: steps.length,
    steps: steps.map(([topic, text, done], index) => ({ index, topic, text, done })),
    more: false,
  };
}

const LIST = {
  today: "2026-12-04",
  loaded_at: NOW,
  notes: [
    plan("2026-W49", [
      ["Docker", "Read the Dockerfile reference", true],
      ["Docker", "Containerise the blog", false],
      ["Kubernetes", "Read the docs", false],
      ["Kubernetes", "Deploy the blog", false],
    ]),
    plan("2026-W48", [["SQL", "Joins", true]]),
  ],
  more: false,
};

const QUIZ = {
  note: "04_Resources/Python.md",
  questions: [
    { question: "Is a list mutable?", answer: "Yes, a list is mutable." },
    { question: "Is a tuple mutable?", answer: "No, a tuple is not." },
  ],
  fallback: null,
};

const STATUS = { vault: true, last: null, quiz: null };

function card(tool: string, scope: string) {
  return {
    type: "approval_needed",
    approval: {
      approval_id: "d".repeat(32),
      operation_hash: "e".repeat(64),
      agent_id: "learning",
      tool,
      target: "C:\\Vault\\02_Areas\\Career\\Study",
      params: {},
      scope,
      data_read: "Each plan's steps",
      data_written_or_sent: "Nothing is written and nothing leaves the PC.",
      destination: "Only the Learning page that asked",
      expected_result: "Each plan's steps, and how many are done",
      risks: "None: nothing is changed.",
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
  await page.route("**/api/learning", (route) => route.fulfill({ json: status }));
}

async function fakeSocket(
  page: Page,
  answer: (frame: Record<string, unknown>, ws: WebSocketRoute) => void,
) {
  const sent: Record<string, unknown>[] = [];
  await page.routeWebSocket("**/api/learning/ws", (ws) => {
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
  await signedIn(page, { vault: false, last: null, quiz: null });
  await page.goto("/learning/");
  await expect(page.getByText("The vault is off")).toBeVisible();
  await expect(page.getByRole("button", { name: "Load study plans" })).toHaveCount(0);
});

test("loading asks for approval, then shows each plan's progress by topic", async ({ page }) => {
  await signedIn(page);
  let socket: WebSocketRoute | null = null;
  const sent = await fakeSocket(page, (frame, ws) => {
    socket = ws;
    if (frame.type === "read")
      ws.send(JSON.stringify(card("learning.read_study", "Count the steps ticked")));
  });
  await page.goto("/learning/");
  await page.getByRole("button", { name: "Load study plans" }).click();
  await expect(page.getByRole("heading", { name: "Read your study plans?" })).toBeVisible();
  await expect(page.getByRole("button", { name: "Load study plans" })).toBeDisabled();
  expect(sent).toEqual([{ type: "read" }]); // the page can't name a folder

  (socket as WebSocketRoute | null)?.send(
    JSON.stringify({
      type: "result",
      approval_id: "d".repeat(32),
      tool: "learning.read_study",
      result: LIST,
    }),
  );
  const week = page.getByRole("region", { name: "Study plan 2026-W49" });
  await expect(week.getByText("25% done")).toBeVisible();
  await expect(week.getByText("1 of 4 steps done")).toBeVisible();
  await expect(week.getByRole("heading", { name: "Docker" })).toBeVisible();
  await expect(week.getByRole("heading", { name: "Kubernetes" })).toBeVisible();
  await expect(week.getByRole("button", { name: /^Tick:/ })).toHaveCount(3);
  await expect(
    page.getByRole("region", { name: "Study plan 2026-W48" }).getByText("100% done"),
  ).toBeVisible();
  await noAxeViolations(page);
});

test("tick sends only the note and the step's place, then shows the new progress", async ({
  page,
}) => {
  await signedIn(page, { ...STATUS, last: LIST });
  let socket: WebSocketRoute | null = null;
  const sent = await fakeSocket(page, (frame, ws) => {
    socket = ws;
    if (frame.type === "tick")
      ws.send(
        JSON.stringify(
          card("obsidian.edit_note", "Tick in Study plan 2026-W49: Containerise the blog"),
        ),
      );
  });
  await page.goto("/learning/");
  await page.getByRole("button", { name: "Tick: Containerise the blog" }).click();
  await expect(page.getByRole("heading", { name: "Tick this step?" })).toBeVisible();
  await expect(page.getByRole("button", { name: "Tick: Read the docs" })).toBeDisabled();
  expect(sent).toEqual([{ type: "tick", path: "02_Areas/Career/Study/2026-W49.md", index: 1 }]);

  const after = {
    ...LIST,
    notes: [
      plan("2026-W49", [
        ["Docker", "Read the Dockerfile reference", true],
        ["Docker", "Containerise the blog", true],
        ["Kubernetes", "Read the docs", false],
        ["Kubernetes", "Deploy the blog", false],
      ]),
      LIST.notes[1],
    ],
  };
  const ws = socket as WebSocketRoute | null;
  ws?.send(
    JSON.stringify({
      type: "result",
      approval_id: "d".repeat(32),
      tool: "obsidian.edit_note",
      result: { note: "02_Areas/Career/Study/2026-W49.md" },
    }),
  );
  ws?.send(JSON.stringify({ type: "study", study: after }));
  await expect(page.locator("main").getByRole("alert")).toContainText("Ticked");
  const week = page.getByRole("region", { name: "Study plan 2026-W49" });
  await expect(week.getByText("50% done")).toBeVisible();
  await expect(page.getByRole("button", { name: "Tick: Containerise the blog" })).toHaveCount(0);
});

test("a quiz asks for approval, then shows questions with hidden answers", async ({ page }) => {
  await signedIn(page);
  let socket: WebSocketRoute | null = null;
  const sent = await fakeSocket(page, (frame, ws) => {
    socket = ws;
    if (frame.type === "quiz")
      ws.send(
        JSON.stringify(card("obsidian.read_note", "Quiz me on the note 04_Resources/Python.md")),
      );
  });
  await page.goto("/learning/");
  await expect(page.getByRole("button", { name: "Quiz me", exact: true })).toBeDisabled();
  await page.getByLabel("Note path").fill("04_Resources/Python.md");
  await page.getByRole("button", { name: "Quiz me", exact: true }).click();
  await expect(page.getByRole("heading", { name: "Quiz you on this note?" })).toBeVisible();
  expect(sent).toEqual([{ type: "quiz", path: "04_Resources/Python.md" }]);

  const ws = socket as WebSocketRoute | null;
  ws?.send(
    JSON.stringify({
      type: "result",
      approval_id: "d".repeat(32),
      tool: "obsidian.read_note",
      result: { path: "04_Resources/Python.md" },
    }),
  );
  ws?.send(JSON.stringify({ type: "quizzing" }));
  await expect(page.getByText("Your local model is writing the questions…")).toBeVisible();
  ws?.send(JSON.stringify({ type: "quiz", quiz: QUIZ }));
  const quiz = page.getByRole("region", { name: "Quiz on 04_Resources/Python.md" });
  await expect(quiz.getByRole("listitem")).toHaveCount(2);
  await expect(quiz.getByText("Yes, a list is mutable.")).toBeHidden();
  await quiz.getByText("Show answer").first().click();
  await expect(quiz.getByText("Yes, a list is mutable.")).toBeVisible();
  await noAxeViolations(page);
});

test("without the local model the quiz says how to fix it", async ({ page }) => {
  await signedIn(page, {
    ...STATUS,
    quiz: { note: "04_Resources/Python.md", questions: [], fallback: "model_missing" },
  });
  await fakeSocket(page, () => undefined);
  await page.goto("/learning/");
  await expect(page.getByText("ollama pull gemma3:4b")).toBeVisible();
});

test("a missing study folder is explained", async ({ page }) => {
  await signedIn(page);
  await fakeSocket(page, (frame, ws) => {
    if (frame.type === "read")
      ws.send(JSON.stringify({ type: "refused", code: "no_study_folder", detail: "" }));
  });
  await page.goto("/learning/");
  await page.getByRole("button", { name: "Load study plans" }).click();
  await expect(page.locator("main").getByRole("alert")).toContainText(
    "no 02_Areas/Career/Study folder",
  );
});
