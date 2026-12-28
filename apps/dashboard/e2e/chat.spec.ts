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
    free_tier_trains: false,
    default: true,
    installed: true,
    loaded: false,
    fits: true,
    reason: "fits",
    switched_off: false,
  },
  {
    name: "qwen3:8b",
    role: "reasoning",
    provider: "ollama",
    cloud: false,
    free_tier_trains: false,
    default: false,
    installed: true,
    loaded: false,
    fits: false,
    reason: "needs about 5.70 GiB of VRAM but only 4.50 GiB is free",
    switched_off: false,
  },
  {
    name: "gemma3:4b",
    role: "vision",
    provider: "ollama",
    cloud: false,
    free_tier_trains: false,
    default: false,
    installed: true,
    loaded: false,
    fits: true,
    reason: "fits",
    switched_off: false,
  },
  {
    name: "openai/gpt-oss-120b",
    role: "Cloud (Groq): strong and fast",
    provider: "groq",
    cloud: true,
    free_tier_trains: false,
    default: false,
    installed: true,
    loaded: false,
    fits: true,
    reason: "does not run on this PC",
    switched_off: false,
  },
  {
    name: "gemini-3.8-flash",
    role: "Cloud (Gemini): harder questions",
    provider: "gemini",
    cloud: true,
    free_tier_trains: true,
    default: false,
    installed: true,
    loaded: false,
    fits: true,
    reason: "does not run on this PC",
    switched_off: false,
  },
  {
    name: "gemini-3.5-flash-lite",
    role: "Cloud (Gemini): everyday",
    provider: "gemini",
    cloud: true,
    free_tier_trains: true,
    default: false,
    installed: false,
    loaded: false,
    fits: true,
    reason: "no API key",
    switched_off: false,
  },
];

const GROQ = "openai/gpt-oss-120b";
const GEMINI = "gemini-3.8-flash";

/** What the runtime sends for a cloud card (a cloud.chat approval, ADR-0022). */
function card(model: string, provider: string, messages: { role: string; content: string }[]) {
  return {
    type: "approval_needed",
    context_messages: messages.length - 1,
    approval: {
      approval_id: "c".repeat(32),
      operation_hash: "d".repeat(64),
      agent_id: "chat",
      tool: "cloud.chat",
      target: `${provider}/${model}`,
      params: { provider, model, messages, classification: "PRIVATE", history: "full" },
      scope: "One chat request, sent once, never retried.",
      data_read: "The chat history on this PC: your new message only.",
      data_written_or_sent: "1 message (about 4 tokens), shown in full under Parameters.",
      destination: `the ${provider} API.`,
      expected_result: "Free tier: $0. On the paid tier it would cost at most $0.00123.",
      risks: "The text leaves this PC and can't be taken back.",
      risk_tier: "R2",
      reversible: false,
      created_at: NOW,
      expires_at: NOW + 300,
      provenance: { conversation_id: null, sources_read: [] },
    },
  };
}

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
      sources: [],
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
      sources: [
        { n: 1, source: "vault", path: "Diary/2026.md", heading: "Diary/2026.md › Monday" },
      ],
      created_at: NOW - 30,
    },
  ],
};

type Sent = {
  type: string;
  content?: string;
  model?: string | null;
  conversation_id?: string | null;
  public?: boolean;
  history?: string;
  search?: boolean;
  approval_id?: string;
};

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

function replyWithSources(ws: WebSocketRoute, model: string, text: string) {
  ws.send(
    JSON.stringify({
      type: "started",
      conversation_id: ID,
      model,
      seq: 1,
      context_messages: 0,
      sources: [
        { n: 1, source: "vault", path: "Recipes/Adobo.md", heading: "Recipes/Adobo.md › Adobo" },
        { n: 2, source: "chats", path: "c1", heading: "an earlier chat: Dinner" },
        {
          n: 3,
          source: "jobs",
          path: "match/m2",
          heading: "Job Finder › Data engineer at Globex",
        },
      ],
      search: null,
    }),
  );
  ws.send(JSON.stringify({ type: "delta", content: text }));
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
  await expect(picker).toHaveValue("auto");
  await expect(picker.locator("option", { hasText: "qwen3:8b" })).toHaveText(/doesn't fit now/);
  // Cloud models are offered, each message needing approval; one without a key can't be chosen.
  await expect(picker.locator("option", { hasText: GROQ })).toHaveText(/cloud, needs approval/);
  await expect(picker.locator("option", { hasText: "flash-lite" })).toHaveText(/no API key/);
  await expect(picker.locator("option", { hasText: "flash-lite" })).toBeDisabled();
  await picker.selectOption("gemma3:4b");

  await page.getByLabel("Message", { exact: true }).fill("Hi Syrion");
  await page.keyboard.press("Enter");
  await expect(messages(page).getByText("Hi Syrion")).toBeVisible();
  await expect(messages(page).getByText("Hello, owner.")).toBeVisible();
  await expect(messages(page).getByText("gemma3:4b")).toBeVisible();
  expect(sent).toEqual([
    {
      type: "send",
      content: "Hi Syrion",
      model: "gemma3:4b",
      conversation_id: null,
      public: false,
      history: "full",
      search: true,
    },
  ]);

  const results = await new AxeBuilder({ page })
    .withTags(["wcag2a", "wcag2aa", "wcag21a", "wcag21aa", "wcag22aa"])
    .analyze();
  expect(results.violations).toEqual([]);
});

test("/calendar makes a Calendar suggestion and sends nothing to a model", async ({ page }) => {
  await signedIn(page);
  const sent = await fakeSocket(page, () => undefined);
  const asked: unknown[] = [];
  await page.route("**/api/calendar/suggest", (route) => {
    asked.push(route.request().postDataJSON());
    return route.fulfill({
      json: {
        id: "a".repeat(32),
        status: "suggested",
        source: "chat",
        title: "Dentist",
        start_date: "2027-01-08",
        end_date: "2027-01-08",
        start_time: "15:00",
        end_time: "16:00",
        location: "",
        notes: "",
        reminder: 30,
        when: "Fri 8 Jan 2027, 3:00 PM to 4:00 PM",
        problem: null,
        approval_id: null,
        read_by: null,
        created_at: 0,
        added_at: null,
      },
    });
  });
  await page.goto("/chat/");
  const box = page.getByLabel("Message", { exact: true });
  await box.fill("/calendar");
  await page.keyboard.press("Enter");
  await expect(page.getByText("Type what to add after /calendar")).toBeVisible();
  await box.fill("/calendar dentist friday 3pm");
  await page.keyboard.press("Enter");
  await expect(
    page.getByText('Suggested "Dentist" for Fri 8 Jan 2027, 3:00 PM to 4:00 PM.'),
  ).toBeVisible();
  await expect(box).toHaveValue("");
  expect(asked).toEqual([{ text: "dentist friday 3pm", source: "chat" }]);
  expect(sent).toEqual([]);
});

test("Auto is the default and each reply shows the model it picked", async ({ page }) => {
  await signedIn(page);
  const sent = await fakeSocket(page, (frame, ws) => {
    if (frame.type !== "send") return;
    reply(ws, "qwen3:8b", "Picked for you.");
    done(ws);
  });
  await page.goto("/chat/");
  const picker = page.getByLabel("Model");
  await expect(picker).toHaveValue("auto");
  await expect(picker.locator("option").first()).toHaveText("Auto – best model that fits now");
  await expect(
    page.getByText("A local model for each message; each reply shows which."),
  ).toBeVisible();

  await page.getByLabel("Message", { exact: true }).fill("Hello");
  await page.keyboard.press("Enter");
  await expect(messages(page).getByText("Picked for you.")).toBeVisible();
  await expect(messages(page).getByText("qwen3:8b")).toBeVisible();
  await expect(picker).toHaveValue("auto"); // still Auto for the next message
  expect(sent.map((f) => f.model)).toEqual(["auto"]);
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

test("a cloud message shows what would leave the PC and waits", async ({ page }) => {
  await signedIn(page);
  const sent = await fakeSocket(page, (frame, ws) => {
    if (frame.type === "send")
      ws.send(JSON.stringify(card(GROQ, "groq", [{ role: "user", content: frame.content ?? "" }])));
    if (frame.type === "discard")
      ws.send(JSON.stringify({ type: "refused", code: "discarded", detail: "" }));
  });
  await page.goto("/chat/");
  await page.getByLabel("Model").selectOption(GROQ);
  await expect(page.getByText("Sending to groq")).toBeVisible();
  await expect(page.getByLabel("This contains nothing private")).not.toBeChecked();
  await page.getByLabel("Message", { exact: true }).fill("Plan my week");
  await page.getByRole("button", { name: "Review and send" }).click();

  const shown = page.getByRole("region", { name: `Send to groq/${GROQ}?` });
  await expect(shown).toBeVisible();
  await expect(shown.getByText("PRIVATE", { exact: true })).toBeVisible();
  await expect(
    shown
      .getByRole("definition")
      .getByText(/^Free tier: \$0\./)
      .first(),
  ).toBeVisible();
  await expect(
    shown
      .getByRole("region", { name: "The messages that would be sent" })
      .getByText("Plan my week"),
  ).toBeVisible();
  await expect(shown.getByRole("button", { name: "Approve and send with passkey" })).toBeVisible();
  await expect(page.getByText("Waiting for your approval. Nothing is sent yet.")).toBeVisible();
  await expect(page.getByRole("button", { name: "Stop reply" })).toHaveCount(0);

  const results = await new AxeBuilder({ page })
    .withTags(["wcag2a", "wcag2aa", "wcag21a", "wcag21aa", "wcag22aa"])
    .analyze();
  expect(results.violations).toEqual([]);

  await shown.getByRole("button", { name: "Discard" }).click();
  await expect(page.getByText("Discarded. Nothing was sent.")).toBeVisible();
  await expect(page.getByLabel("Message", { exact: true })).toHaveValue("Plan my week");
  await expect(shown).toHaveCount(0);
  expect(sent).toEqual([
    {
      type: "send",
      content: "Plan my week",
      model: GROQ,
      conversation_id: null,
      public: false,
      history: "full",
      search: true,
    },
    { type: "discard", approval_id: "c".repeat(32) },
  ]);
});

test("Gemini gets only what is marked as containing nothing private", async ({ page }) => {
  await signedIn(page);
  const sent = await fakeSocket(page, (frame, ws) => {
    if (frame.type === "send")
      ws.send(JSON.stringify(card(GEMINI, "gemini", [{ role: "user", content: "x" }])));
  });
  await page.goto("/chat/");
  await page.getByLabel("Model").selectOption(GEMINI);
  await page.getByLabel("Message", { exact: true }).fill("What is a haiku?");
  await expect(page.getByText(/Required: gemini.s free tier may use requests/)).toBeVisible();
  await expect(page.getByRole("button", { name: "Review and send" })).toBeDisabled();
  await page.getByLabel("This contains nothing private").check();
  await page.getByRole("button", { name: "Review and send" }).click();
  await expect(page.getByRole("region", { name: /Send to gemini/ })).toBeVisible();
  expect(sent[0]).toMatchObject({ model: GEMINI, public: true });
});

test("a cloud failure offers other models and never picks one itself", async ({ page }) => {
  await signedIn(page);
  const sent = await fakeSocket(page, (frame, ws) => {
    if (frame.type === "send" && frame.model === GROQ)
      ws.send(
        JSON.stringify({
          type: "refused",
          code: "rate_limited",
          detail: "Groq's free daily request limit is used up; it resets at 00:00 UTC.",
        }),
      );
    if (frame.type === "send" && frame.model === DEFAULT) {
      reply(ws, DEFAULT, "Here on the PC.");
      done(ws);
    }
  });
  await page.goto("/chat/");
  await page.getByLabel("Model").selectOption(GROQ);
  await page.getByLabel("Message", { exact: true }).fill("Plan my week");
  await page.getByRole("button", { name: "Review and send" }).click();
  await expect(page.getByText(/free daily request limit is used up/)).toBeVisible();
  const offer = page.getByRole("group", { name: "Try another model" });
  await expect(offer.getByRole("button")).toHaveCount(3);
  await expect(offer.getByRole("button", { name: `Try ${DEFAULT}` })).toBeVisible();
  // The model without a key, the one that doesn't fit and the one that failed aren't offered.
  await expect(offer.getByRole("button", { name: /flash-lite|qwen3:8b|gpt-oss/ })).toHaveCount(0);
  expect(sent).toHaveLength(1);

  await offer.getByRole("button", { name: `Try ${DEFAULT}` }).click();
  await expect(messages(page).getByText("Here on the PC.")).toBeVisible();
  await expect(page.getByLabel("Model")).toHaveValue(DEFAULT);
  expect(sent.map((f) => f.model)).toEqual([GROQ, DEFAULT]);
});

test("a used-up daily limit says so and offers other models", async ({ page }) => {
  await signedIn(page);
  const sent = await fakeSocket(page, (frame, ws) => {
    if (frame.type === "send" && frame.model === GROQ)
      ws.send(
        JSON.stringify({
          type: "refused",
          code: "daily_limit",
          detail:
            "openai/gpt-oss-120b has reached Syrion's limit of 900 requests in 24 hours. Change it with `syrion cloud limits` at the PC.",
        }),
      );
  });
  await page.goto("/chat/");
  await page.getByLabel("Model").selectOption(GROQ);
  await page.getByLabel("Message", { exact: true }).fill("Plan my week");
  await page.getByRole("button", { name: "Review and send" }).click();
  await expect(page.getByText(/limit of 900 requests in 24 hours/)).toBeVisible();
  const offer = page.getByRole("group", { name: "Try another model" });
  await expect(offer.getByRole("button", { name: `Try ${DEFAULT}` })).toBeVisible();
  expect(sent).toHaveLength(1); // nothing else was sent: the owner picks
});

test("a saved message shows what was attached, closed until opened", async ({ page }) => {
  await signedIn(page, [SAVED]);
  const [asked, answered] = DETAIL.messages;
  const attachment = {
    kind: "note",
    title: "Plans/week.md",
    text: "Monday: groceries",
    trimmed: true,
  };
  // Registered last, so it answers instead of the plain conversation.
  await page.route(`**/api/chat/conversations/${ID}`, (route) =>
    route.fulfill({ json: { ...DETAIL, messages: [{ ...asked, attachment }, answered] } }),
  );
  await page.goto("/chat/");
  await page.getByRole("button", { name: "Plan my week", exact: true }).click();
  const summary = messages(page).getByText("Note: Plans/week.md");
  await expect(summary).toBeVisible();
  await expect(messages(page).getByText("Monday: groceries", { exact: true })).toBeHidden();
  await summary.click();
  await expect(messages(page).getByText("Monday: groceries", { exact: true })).toBeVisible();
  await expect(messages(page).getByText("Shortened to fit.")).toBeVisible();
  // Nothing is waiting to be attached to the next message.
  await expect(page.getByRole("group", { name: "Attachment" })).toHaveCount(0);
});

test("an answer from your data lists its sources, closed until opened", async ({ page }) => {
  await signedIn(page);
  const sent = await fakeSocket(page, (frame, ws) => {
    if (frame.type !== "send") return;
    replyWithSources(ws, DEFAULT, "Cane vinegar [1].");
    done(ws);
  });
  await page.goto("/chat/");
  await expect(page.getByLabel("Search my data")).toBeChecked();
  await page.getByLabel("Message", { exact: true }).fill("Which vinegar for adobo?");
  await page.keyboard.press("Enter");
  const summary = messages(page).getByText("3 sources from your data");
  await expect(summary).toBeVisible();
  await expect(messages(page).getByText("[1] Note: Recipes/Adobo.md › Adobo")).toBeHidden();
  await summary.click();
  await expect(messages(page).getByText("[1] Note: Recipes/Adobo.md › Adobo")).toBeVisible();
  await expect(messages(page).getByText("[2] Past chat: an earlier chat: Dinner")).toBeVisible();
  await expect(messages(page).getByText("[3] Job Finder › Data engineer at Globex")).toBeVisible();
  expect(sent[0]).toMatchObject({ search: true });
});

test("unticked, or to a free tier that trains, nothing is searched", async ({ page }) => {
  await signedIn(page);
  const sent = await fakeSocket(page, (frame, ws) => {
    if (frame.type !== "send") return;
    reply(ws, DEFAULT, "ok");
    done(ws);
  });
  await page.goto("/chat/");
  await page.getByLabel("Search my data").uncheck();
  await page.getByLabel("Message", { exact: true }).fill("Hi");
  await page.keyboard.press("Enter");
  await expect(messages(page).getByText("ok", { exact: true })).toBeVisible();
  expect(sent[0]).toMatchObject({ search: false });
  await page.getByLabel("Model").selectOption(GEMINI);
  await expect(page.getByLabel("Search my data")).toBeDisabled();
  await expect(page.getByLabel("Search my data")).not.toBeChecked();
});

test("a saved answer keeps its sources", async ({ page }) => {
  await signedIn(page, [SAVED]);
  await page.goto("/chat/");
  await page.getByRole("button", { name: "Plan my week", exact: true }).click();
  await messages(page).getByText("1 source from your data").click();
  await expect(messages(page).getByText("[1] Note: Diary/2026.md › Monday")).toBeVisible();
});
