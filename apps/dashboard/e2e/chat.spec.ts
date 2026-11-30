import AxeBuilder from "@axe-core/playwright";
import { expect, test, type Page, type WebSocketRoute } from "@playwright/test";

import type { ConversationDetail, Conversation, SystemStatus } from "../src/lib/runtime";

const NOW = Math.floor(Date.now() / 1000);
const DEFAULT = "qwen3:4b-instruct-2507-q4_K_M";
const ID = "a".repeat(32);

const SESSION = {
  created_at: NOW,
  expires_at: NOW + 3600,
  idle_expires_at: NOW + 900,
  passkey_id: "0".repeat(32),
  passkey_label: "Test PC",
};

const MODELS: SystemStatus["models"] = [
  {
    name: DEFAULT,
    role: "instruct",
    provider: "ollama",
    cloud: false,
    default: true,
    installed: true,
    loaded: false,
    fits: true,
    reason: "fits",
  },
  {
    name: "qwen3:8b",
    role: "reasoning",
    provider: "ollama",
    cloud: false,
    default: false,
    installed: true,
    loaded: false,
    fits: false,
    reason: "needs about 5.70 GiB of VRAM but only 4.50 GiB is free",
  },
  {
    name: "gemma3:4b",
    role: "vision",
    provider: "ollama",
    cloud: false,
    default: false,
    installed: true,
    loaded: false,
    fits: true,
    reason: "fits",
  },
  {
    name: "openai/gpt-oss-120b",
    role: "Cloud (Groq): strong and fast",
    provider: "groq",
    cloud: true,
    default: false,
    installed: true,
    loaded: false,
    fits: true,
    reason: "does not run on this PC",
  },
];

const STATUS = {
  taken_at: NOW,
  cpu: { available: true, reason: null, percent: 10, cores: 16 },
  memory: { available: true, reason: null, total_bytes: 1, available_bytes: 1 },
  disk: { available: true, reason: null, total_bytes: 1, free_bytes: 1 },
  gpu: { available: false, reason: "none", devices: [] },
  ollama: { reachable: true, version: "0.40.16", detail: null, loaded: [] },
  models: MODELS,
} as SystemStatus;

const SAVED: Conversation = {
  id: ID,
  title: "Plan my week",
  created_at: NOW - 60,
  updated_at: NOW - 30,
  messages: 2,
};

const DETAIL: ConversationDetail = {
  conversation: SAVED,
  messages: [
    {
      seq: 1,
      role: "user",
      content: "Plan my week",
      tool_calls: [],
      model: null,
      status: "complete",
      error_code: null,
      created_at: NOW - 60,
    },
    {
      seq: 2,
      role: "assistant",
      content: "Monday: groceries.",
      tool_calls: [],
      model: "gemma3:4b",
      status: "stopped",
      error_code: null,
      created_at: NOW - 30,
    },
  ],
};

type Sent = { type: string; content?: string; model?: string | null; conversation_id?: string };

async function signedIn(page: Page, history: Conversation[] = []) {
  const state = { history, deleted: [] as string[] };
  await page.route("**/api/auth/session", (route) => route.fulfill({ json: SESSION }));
  await page.route("**/api/approvals", (route) => route.fulfill({ json: [] }));
  await page.route("**/api/stop", (route) =>
    route.fulfill({
      json: {
        stopped: false,
        stop_id: null,
        source: null,
        reason: null,
        engaged_at: null,
        in_flight: [],
      },
    }),
  );
  await page.route("**/api/system/status", (route) => route.fulfill({ json: STATUS }));
  await page.route("**/api/chat/conversations", (route) =>
    route.fulfill({ json: { conversations: state.history } }),
  );
  await page.route(`**/api/chat/conversations/${ID}`, (route) => route.fulfill({ json: DETAIL }));
  await page.route(`**/api/chat/conversations/${ID}/delete`, (route) => {
    state.deleted.push(ID);
    state.history = state.history.filter((c) => c.id !== ID);
    return route.fulfill({ json: { conversations: 1, messages: 2 } });
  });
  await page.route("**/api/chat/conversations/delete-all", (route) => {
    state.deleted.push("all");
    state.history = [];
    return route.fulfill({ json: { conversations: 1, messages: 2 } });
  });
  return state;
}

/** A fake runtime socket: records what the page sends and lets the test answer. */
async function fakeSocket(page: Page, answer: (frame: Sent, ws: WebSocketRoute) => void) {
  const sent: Sent[] = [];
  await page.routeWebSocket("**/api/chat/ws", (ws) => {
    ws.onMessage((message) => {
      const frame = JSON.parse(String(message)) as Sent;
      sent.push(frame);
      answer(frame, ws);
    });
  });
  return sent;
}

function reply(ws: WebSocketRoute, model: string, ...parts: string[]) {
  ws.send(
    JSON.stringify({
      type: "started",
      conversation_id: ID,
      model,
      seq: 1,
      context_messages: 0,
    }),
  );
  for (const content of parts) ws.send(JSON.stringify({ type: "delta", content }));
}

function done(ws: WebSocketRoute, status = "complete") {
  ws.send(JSON.stringify({ type: "done", status, seq: 2, error_code: null, detail: "" }));
}

const messages = (page: Page) => page.getByRole("list", { name: "Messages" });

test("the chat asks a signed-out visitor to sign in", async ({ page }) => {
  await page.route("**/api/auth/session", (route) =>
    route.fulfill({ status: 401, json: { error: "unauthenticated" } }),
  );
  await page.goto("/chat/");
  await expect(page.getByText("Sign in to see your conversations")).toBeVisible();
});

test("a reply streams in with the chosen model shown", async ({ page }) => {
  await signedIn(page);
  const sent = await fakeSocket(page, (frame, ws) => {
    if (frame.type !== "send") return;
    reply(ws, frame.model ?? DEFAULT, "Hello", ", owner.");
    done(ws);
  });
  await page.goto("/chat/");
  const picker = page.getByLabel("Model");
  await expect(picker).toHaveValue(DEFAULT);
  await expect(picker.locator("option", { hasText: "qwen3:8b" })).toHaveText(/doesn't fit now/);
  // Cloud models aren't offered until each message can be approved (ADR-0021).
  await expect(picker.locator("option")).toHaveCount(3);
  await expect(picker.locator("option", { hasText: "gpt-oss" })).toHaveCount(0);
  await picker.selectOption("gemma3:4b");

  await page.getByLabel("Message", { exact: true }).fill("Hi Syrion");
  await page.keyboard.press("Enter");
  await expect(messages(page).getByText("Hi Syrion")).toBeVisible();
  await expect(messages(page).getByText("Hello, owner.")).toBeVisible();
  await expect(messages(page).getByText("gemma3:4b")).toBeVisible();
  expect(sent).toEqual([
    { type: "send", content: "Hi Syrion", model: "gemma3:4b", conversation_id: null },
  ]);

  const results = await new AxeBuilder({ page })
    .withTags(["wcag2a", "wcag2aa", "wcag21a", "wcag21aa", "wcag22aa"])
    .analyze();
  expect(results.violations).toEqual([]);
});

test("Stop sends a stop and marks the reply stopped", async ({ page }) => {
  await signedIn(page);
  const sent = await fakeSocket(page, (frame, ws) => {
    if (frame.type === "send") reply(ws, DEFAULT, "Once upon");
    if (frame.type === "stop") done(ws, "stopped");
  });
  await page.goto("/chat/");
  await page.getByLabel("Message", { exact: true }).fill("Tell me a story");
  await page.getByRole("button", { name: "Send" }).click();
  await expect(page.getByText(`Replying with ${DEFAULT}…`)).toBeVisible();
  await expect(messages(page).getByText("Once upon")).toBeVisible();
  await page.getByRole("button", { name: "Stop reply" }).click();
  await expect(messages(page).getByText("Stopped")).toBeVisible();
  await expect(page.getByRole("button", { name: "Send" })).toBeVisible();
  expect(sent.map((f) => f.type)).toEqual(["send", "stop"]);
});

test("a refusal explains why and gives the text back", async ({ page }) => {
  await signedIn(page);
  await fakeSocket(page, (_frame, ws) =>
    ws.send(
      JSON.stringify({
        type: "refused",
        code: "insufficient_resources",
        detail: "qwen3:8b needs about 5.70 GiB of VRAM; models that fit now: gemma3:4b",
      }),
    ),
  );
  await page.goto("/chat/");
  await page.getByLabel("Message", { exact: true }).fill("Hello");
  await page.getByRole("button", { name: "Send" }).click();
  await expect(
    page.getByText(/Not enough free memory: .*models that fit now: gemma3:4b/),
  ).toBeVisible();
  await expect(page.getByLabel("Message", { exact: true })).toHaveValue("Hello");
  await expect(messages(page).getByText("Hello")).toHaveCount(0);
});

test("tool calls are shown, never run", async ({ page }) => {
  await signedIn(page);
  await fakeSocket(page, (_frame, ws) => {
    reply(ws, DEFAULT);
    ws.send(
      JSON.stringify({
        type: "tool_calls",
        calls: [{ name: "delete_file", arguments: { path: "C:/notes.txt" } }],
      }),
    );
    done(ws);
  });
  await page.goto("/chat/");
  await page.getByLabel("Message", { exact: true }).fill("Clean up");
  await page.getByRole("button", { name: "Send" }).click();
  await expect(messages(page).getByText(/not run: the chat has no tools/)).toBeVisible();
  await expect(messages(page).getByText('delete_file({"path":"C:/notes.txt"})')).toBeVisible();
});

test("history opens, and deletes one or all after confirming", async ({ page }) => {
  const state = await signedIn(page, [SAVED]);
  await page.goto("/chat/");
  await page.getByRole("button", { name: "Plan my week", exact: true }).click();
  await expect(messages(page).getByText("Monday: groceries.")).toBeVisible();
  await expect(messages(page).getByText("Stopped")).toBeVisible();

  await page.getByRole("button", { name: "Delete all history" }).click();
  await expect(page.getByText("Delete all 1 conversations?")).toBeVisible();
  await page.getByRole("button", { name: "Cancel" }).click();
  expect(state.deleted).toEqual([]);

  await page.getByRole("button", { name: "Delete conversation: Plan my week" }).click();
  await expect(page.getByText("No saved conversations.")).toBeVisible();
  await expect(messages(page).getByText("Monday: groceries.")).toHaveCount(0);
  expect(state.deleted).toEqual([ID]);
});

test("delete all clears the history", async ({ page }) => {
  const state = await signedIn(page, [SAVED]);
  await page.goto("/chat/");
  await page.getByRole("button", { name: "Delete all history" }).click();
  await page.getByRole("button", { name: "Delete all", exact: true }).click();
  await expect(page.getByText("No saved conversations.")).toBeVisible();
  expect(state.deleted).toEqual(["all"]);
});
