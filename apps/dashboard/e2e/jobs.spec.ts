import AxeBuilder from "@axe-core/playwright";
import { expect, test, type Page, type WebSocketRoute } from "@playwright/test";

import type { JobsResult, Match } from "../src/lib/jobs";

const NOW = Math.floor(Date.now() / 1000);
const REPO = "C:\\Users\\me\\job-finder";

const SESSION = {
  created_at: NOW,
  expires_at: NOW + 3600,
  idle_expires_at: NOW + 900,
  passkey_id: "0".repeat(32),
  passkey_label: "Test PC",
};

const CARD = {
  type: "approval_needed",
  approval: {
    approval_id: "j".repeat(32),
    operation_hash: "e".repeat(64),
    agent_id: "jobs",
    tool: "jobfinder.read",
    target: REPO,
    params: {},
    scope: `Read Job Finder's latest matches from ${REPO}`,
    data_read: "git fetches the newest main from GitHub with your saved sign-in.",
    data_written_or_sent: "git updates its own copy of GitHub's main inside the clone.",
    destination: "Only the Jobs page that asked",
    expected_result: "Today's brief and every match",
    risks: "Job text is shown as plain text only.",
    risk_tier: "R0",
    reversible: true,
    created_at: NOW,
    expires_at: NOW + 300,
    provenance: { conversation_id: null, sources_read: [] },
  },
};

function match(id: string, fields: Partial<Match> = {}): Match {
  return {
    id,
    title: `Developer ${id}`,
    company: "Acme",
    location: "Remote, Canada",
    remote: true,
    contract: false,
    job_type: "full_time",
    salary: "",
    source: "greenhouse",
    bucket: "remote_canada",
    posted: "2026-11-30",
    found: "2026-12-01",
    url: `https://jobs.example/${id}`,
    score: 50,
    eligible: true,
    why: [],
    gaps: [],
    score_reason: "",
    company_summary: "",
    tech_stack: [],
    facts: [],
    letter_subject: "",
    letter: "",
    questions: [],
    ask_them: [],
    ...fields,
  };
}

const RESULT: JobsResult = {
  fetched: false,
  fetch_problem: "offline",
  commit: "140c9d5" + "0".repeat(33),
  committed: "2026-12-01T11:04:00+00:00",
  skipped: 0,
  brief: { date: "2026-12-01", new: 2, top: ["a", "b"] },
  report: {
    date: "2026-12-01",
    lesson: {
      topic: "PDF export (pamangan.com)",
      text: "The frontend uses @react-pdf/renderer.\n\n• Why it matters: printable meal plans.",
    },
    search: "Searched beyond the fixed searches.\nLLM developer · 20",
  },
  guides: [
    {
      project: "devquiz",
      note: "Written by the project study agent on 2026-11-24. AI can be wrong.",
      sections: [
        { title: "What it is", text: "DevQuiz is a FastAPI backend." },
        { title: "Tech and why it's used", text: "Tech · Its job\nFastAPI · The API" },
      ],
    },
  ],
  matches: [
    match("a", {
      title: "Senior Python Developer",
      company: "Northwind",
      score: 88,
      why: ["Five years of Python"],
      gaps: ["No Kubernetes"],
      tech_stack: ["Python", "FastAPI"],
      letter_subject: "Application: Senior Python Developer",
      letter: "Dear Northwind team,\n\nI build things.",
      questions: [
        { type: "technical", question: "How do you test async code?", talking_points: ["pytest"] },
      ],
      ask_them: ["How big is the team?"],
    }),
    match("b", { title: "Frontend Developer", company: "Contoso", score: 61 }),
    match("old", {
      title: "Ottawa Analyst",
      company: "Fabrikam",
      score: 40,
      bucket: "ottawa",
      found: "2026-11-29",
    }),
    match("x", { title: "Ineligible Role", score: 30, eligible: false }),
  ],
};

async function signedIn(page: Page, repo: string | null = REPO, githubKey = false) {
  await page.route("**/api/auth/session", (route) => route.fulfill({ json: SESSION }));
  await page.route("**/api/approvals", (route) => route.fulfill({ json: [] }));
  await page.route("**/api/jobs", (route) =>
    route.fulfill({ json: { repo, enabled: true, github_key: githubKey } }),
  );
}

const RUN_CARD = {
  type: "approval_needed",
  approval: {
    ...CARD.approval,
    approval_id: "r".repeat(32),
    tool: "jobfinder.run",
    scope: "Start Job Finder's daily.yml workflow on GitHub now",
    data_written_or_sent:
      "One request to api.github.com to start daily.yml on main, with no inputs.",
    destination: "GitHub, for the repository in the clone's origin",
    risk_tier: "R2",
    reversible: false,
  },
};

async function fakeSocket(
  page: Page,
  answer: (frame: { type: string }, ws: WebSocketRoute) => void,
) {
  const sent: { type: string }[] = [];
  await page.routeWebSocket("**/api/jobs/ws", (ws) => {
    ws.onMessage((message) => {
      const frame = JSON.parse(String(message)) as { type: string };
      sent.push(frame);
      answer(frame, ws);
    });
  });
  return sent;
}

test("without a clone the page says how to set one", async ({ page }) => {
  await signedIn(page, null);
  await page.goto("/jobs/");
  await expect(page.getByText("Job Finder isn't set")).toBeVisible();
  await expect(page.getByText("uv run syrion jobs set")).toBeVisible();
});

test("loading asks for approval, then shows the brief and every match", async ({ page }) => {
  await signedIn(page);
  let socket: WebSocketRoute | null = null;
  const sent = await fakeSocket(page, (frame, ws) => {
    socket = ws;
    if (frame.type === "read") ws.send(JSON.stringify(CARD));
  });
  await page.goto("/jobs/");
  await expect(page.getByText(REPO)).toBeVisible();
  await page.getByRole("button", { name: "Load today's matches" }).click();
  await expect(page.getByRole("heading", { name: "Read Job Finder's matches?" })).toBeVisible();
  await expect(page.getByRole("button", { name: "Approve with passkey" })).toBeVisible();
  expect(sent).toEqual([{ type: "read" }]);

  // The runtime sends the result once the card is approved (here, as if it just was).
  (socket as WebSocketRoute | null)?.send(
    JSON.stringify({
      type: "result",
      approval_id: CARD.approval.approval_id,
      tool: "jobfinder.read",
      result: RESULT,
    }),
  );
  const brief = page.getByRole("region", { name: "Today's brief" });
  await expect(brief.getByText("found 2 matches you're eligible for")).toBeVisible();
  await expect(brief.getByText("Senior Python Developer")).toBeVisible();
  await expect(brief.getByText("GitHub couldn't be reached")).toBeVisible();
  await expect(page.getByRole("heading", { name: "Read Job Finder's matches?" })).toBeHidden();

  // Eligible only by default: the ineligible role is hidden until that box is cleared.
  await expect(page.getByText("3 matches of 4")).toBeVisible();
  await page.getByLabel("Eligible only").uncheck();
  await expect(page.getByText("4 matches of 4")).toBeVisible();
  await page.getByLabel("Newest run only").check();
  await expect(page.getByText("3 matches of 4")).toBeVisible();
  await page.getByLabel("Newest run only").uncheck();
  await page.getByLabel("Where").selectOption("ottawa");
  await expect(page.getByText("1 match of 4")).toBeVisible();
  await page.getByLabel("Where").selectOption("");
  await page.getByLabel("Find").fill("fastapi");
  await expect(page.getByText("1 match of 4")).toBeVisible();

  // A card opens to the details, the letter and the interview prep, all as text.
  const all = page.getByRole("region", { name: "All matches" });
  await all.getByText("Senior Python Developer", { exact: true }).click();
  await expect(all.getByText("Five years of Python")).toBeVisible();
  await expect(all.getByText("No Kubernetes")).toBeVisible();
  await expect(all.getByText("Dear Northwind team,")).toBeVisible();
  await expect(all.getByText("How do you test async code?")).toBeVisible();
  await expect(all.getByText("Syrion never applies for you")).toBeVisible();
  const posting = all.getByRole("link", { name: "Open the posting" });
  await expect(posting).toHaveAttribute("href", "https://jobs.example/a");
  await expect(posting).toHaveAttribute("target", "_blank");
  await expect(posting).toHaveAttribute("rel", /noopener/);

  // The newest report's lesson, how the search went, and the study guides, all as text (8a-2a).
  const lesson = page.getByRole("region", { name: /Today's lesson/ });
  await expect(lesson.getByText("PDF export (pamangan.com)")).toBeVisible();
  await expect(lesson.getByText("printable meal plans", { exact: false })).toBeVisible();
  await expect(lesson.getByText("It can be wrong")).toBeVisible();
  await expect(lesson.getByText("LLM developer · 20", { exact: false })).toBeHidden();
  await lesson.getByText("How the search went").click();
  await expect(lesson.getByText("LLM developer · 20", { exact: false })).toBeVisible();
  const guides = page.getByRole("region", { name: "Study guides" });
  await expect(guides.getByText("DevQuiz is a FastAPI backend.")).toBeHidden();
  await guides.getByText("devquiz", { exact: true }).click();
  await expect(guides.getByText("DevQuiz is a FastAPI backend.")).toBeVisible();
  await expect(guides.getByRole("heading", { name: "Tech and why it's used" })).toBeVisible();

  const results = await new AxeBuilder({ page })
    .withTags(["wcag2a", "wcag2aa", "wcag21a", "wcag21aa", "wcag22aa"])
    .analyze();
  expect(results.violations).toEqual([]);

  // Home shows the same brief from memory, without another approval.
  await page.getByRole("navigation", { name: "Main" }).getByRole("link", { name: "Home" }).click();
  await expect(page.getByText("2 matches on 2026-12-01")).toBeVisible();
});

test("discarding the card cancels it and a refusal is explained", async ({ page }) => {
  await signedIn(page);
  const sent = await fakeSocket(page, (frame, ws) => {
    if (frame.type === "read" && sent.filter((f) => f.type === "read").length === 1)
      ws.send(JSON.stringify(CARD));
    else if (frame.type === "read")
      ws.send(JSON.stringify({ type: "refused", code: "source_off", detail: "" }));
    else if (frame.type === "cancel")
      ws.send(
        JSON.stringify({
          type: "ended",
          approval_id: CARD.approval.approval_id,
          status: "cancelled",
        }),
      );
  });
  await page.goto("/jobs/");
  await page.getByRole("button", { name: "Load today's matches" }).click();
  await page.getByRole("button", { name: "Discard" }).click();
  await expect(page.getByText("The request was discarded. Nothing was read.")).toBeVisible();
  await page.getByRole("button", { name: "Load today's matches" }).click();
  await expect(page.getByText("Job Finder is switched off in Settings")).toBeVisible();
  expect(sent.map((f) => f.type)).toEqual(["read", "cancel", "read"]);
});

test("without a GitHub token, Start a fresh run is off and says how to set one", async ({
  page,
}) => {
  await signedIn(page);
  await page.goto("/jobs/");
  await expect(page.getByRole("button", { name: "Start a fresh run" })).toBeDisabled();
  await expect(page.getByText("uv run syrion keys set github")).toBeVisible();
});

test("Start a fresh run asks for approval, then links to the run on GitHub", async ({ page }) => {
  await signedIn(page, REPO, true);
  let socket: WebSocketRoute | null = null;
  let runs = 0;
  const sent = await fakeSocket(page, (frame, ws) => {
    socket = ws;
    if (frame.type !== "run") {
      if (frame.type === "cancel")
        ws.send(
          JSON.stringify({
            type: "ended",
            approval_id: RUN_CARD.approval.approval_id,
            status: "cancelled",
          }),
        );
      return;
    }
    runs += 1;
    if (runs === 2) ws.send(JSON.stringify({ type: "refused", code: "run_going", detail: "" }));
    else ws.send(JSON.stringify(RUN_CARD));
  });
  await page.goto("/jobs/");
  await expect(page.getByText("uv run syrion keys set github")).toBeHidden();
  const start = page.getByRole("button", { name: "Start a fresh run" });

  await start.click();
  await expect(
    page.getByRole("heading", { name: "Start a fresh Job Finder run on GitHub?" }),
  ).toBeVisible();
  await page.getByRole("button", { name: "Discard" }).click();
  await expect(page.getByText("The request was discarded. No run was started.")).toBeVisible();

  await start.click();
  await expect(page.getByText("A Job Finder run is already queued or running")).toBeVisible();

  await start.click();
  await expect(page.getByRole("button", { name: "Approve with passkey" })).toBeVisible();
  (socket as WebSocketRoute | null)?.send(
    JSON.stringify({
      type: "result",
      approval_id: RUN_CARD.approval.approval_id,
      tool: "jobfinder.run",
      result: {
        started: true,
        repo: "JPTWeb01/job-finder",
        workflow: "daily.yml",
        branch: "main",
        runs_url: "https://github.com/JPTWeb01/job-finder/actions/workflows/daily.yml",
      },
    }),
  );
  const done = page.getByRole("region", { name: "Run started" });
  await expect(done.getByText("Job Finder run started")).toBeVisible();
  await expect(done.getByText("press Load again", { exact: false })).toBeVisible();
  const watch = done.getByRole("link", { name: "Watch it on GitHub" });
  await expect(watch).toHaveAttribute(
    "href",
    "https://github.com/JPTWeb01/job-finder/actions/workflows/daily.yml",
  );
  await expect(watch).toHaveAttribute("rel", /noopener/);
  // Nothing was read: the matches still need their own approved load.
  await expect(page.getByRole("button", { name: "Load today's matches" })).toBeEnabled();
  expect(sent.map((f) => f.type)).toEqual(["run", "cancel", "run", "run"]);

  const results = await new AxeBuilder({ page })
    .withTags(["wcag2a", "wcag2aa", "wcag21a", "wcag21aa", "wcag22aa"])
    .analyze();
  expect(results.violations).toEqual([]);
});

test("a runtime older than the Jobs page says to restart it", async ({ page }) => {
  await page.route("**/api/auth/session", (route) => route.fulfill({ json: SESSION }));
  await page.route("**/api/approvals", (route) => route.fulfill({ json: [] }));
  await page.route("**/api/jobs", (route) =>
    route.fulfill({ status: 404, json: { detail: "Not Found" } }),
  );
  await page.goto("/jobs/");
  await expect(page.getByText("Restart Syrion on the PC")).toBeVisible();
  await expect(page.getByText("That passkey no longer exists")).toHaveCount(0);
});

// -- Ask in Chat (ADR-0032) ----------------------------------------------------------------------

const DEFAULT = "qwen3:4b-instruct-2507-q4_K_M";
const GROQ = "openai/gpt-oss-120b";
const GEMINI = "gemini-3.8-flash";

function model(name: string, provider: string, fields: Record<string, unknown> = {}) {
  return {
    name,
    role: name,
    provider,
    cloud: provider !== "ollama",
    free_tier_trains: provider === "gemini",
    default: name === DEFAULT,
    installed: true,
    loaded: false,
    fits: true,
    reason: "fits",
    switched_off: false,
    ...fields,
  };
}

const STATUS = {
  taken_at: NOW,
  cpu: { available: true, reason: null, percent: 10, cores: 16 },
  memory: { available: true, reason: null, total_bytes: 1, available_bytes: 1 },
  disk: { available: true, reason: null, total_bytes: 1, free_bytes: 1 },
  gpu: { available: false, reason: "none", devices: [] },
  ollama: { reachable: true, version: "0.40.16", detail: null, loaded: [] },
  models: [
    model(DEFAULT, "ollama"),
    model("gemma3:4b", "ollama"),
    model(GROQ, "groq"),
    model(GEMINI, "gemini"),
  ],
};

type ChatSent = { type: string; model?: string | null; public?: boolean; attachment?: unknown };

/** Signs in, loads the matches as if approved, and fakes the chat's runtime. */
async function loadedWithChat(page: Page, answer: (frame: ChatSent, ws: WebSocketRoute) => void) {
  await signedIn(page);
  await page.route("**/api/system/status", (route) => route.fulfill({ json: STATUS }));
  await page.route("**/api/chat/conversations", (route) =>
    route.fulfill({ json: { conversations: [] } }),
  );
  const sent: ChatSent[] = [];
  await page.routeWebSocket("**/api/chat/ws", (ws) => {
    ws.onMessage((message) => {
      const frame = JSON.parse(String(message)) as ChatSent;
      sent.push(frame);
      answer(frame, ws);
    });
  });
  await fakeSocket(page, (frame, ws) => {
    if (frame.type === "read")
      ws.send(
        JSON.stringify({
          type: "result",
          approval_id: CARD.approval.approval_id,
          tool: "jobfinder.read",
          result: RESULT,
        }),
      );
  });
  await page.goto("/jobs/");
  await page.getByRole("button", { name: "Load today's matches" }).click();
  await expect(page.getByRole("region", { name: "Today's brief" })).toBeVisible();
  return sent;
}

test("Ask in Chat attaches a match, kept private and fenced for the model", async ({ page }) => {
  let refuseOnce = true;
  const sent = await loadedWithChat(page, (frame, ws) => {
    if (frame.type !== "send") return;
    if (refuseOnce) {
      refuseOnce = false;
      ws.send(JSON.stringify({ type: "refused", code: "context_too_long", detail: "" }));
      return;
    }
    ws.send(
      JSON.stringify({
        type: "started",
        conversation_id: "a".repeat(32),
        model: frame.model,
        seq: 1,
        context_messages: 0,
      }),
    );
    ws.send(JSON.stringify({ type: "delta", content: "It fits well." }));
    ws.send(
      JSON.stringify({ type: "done", status: "complete", seq: 2, error_code: null, detail: "" }),
    );
  });
  const all = page.getByRole("region", { name: "All matches" });
  await all.getByText("Senior Python Developer", { exact: true }).click();
  await all.getByRole("button", { name: "Ask in Chat" }).click();

  await expect(page).toHaveURL(/\/chat\/$/);
  const chip = page.getByRole("group", { name: "Attachment" });
  await expect(chip.getByText("Job match: Senior Python Developer · Northwind")).toBeVisible();
  await expect(chip.getByText("never as instructions")).toBeVisible();
  const results = await new AxeBuilder({ page })
    .withTags(["wcag2a", "wcag2aa", "wcag21a", "wcag21aa", "wcag22aa"])
    .analyze();
  expect(results.violations).toEqual([]);

  // A cloud model gets it only as PRIVATE; Gemini's free tier never gets it.
  await page.getByLabel("Model", { exact: true }).selectOption(GROQ);
  await expect(page.getByLabel("This contains nothing private")).toBeDisabled();
  await expect(page.getByText(/Off: something is attached/)).toBeVisible();
  await page.getByLabel("Model", { exact: true }).selectOption(GEMINI);
  await expect(page.getByText(/gemini never gets attachments/)).toBeVisible();
  await page.getByLabel("Message", { exact: true }).fill("Should I apply?");
  await expect(page.getByRole("button", { name: "Review and send" })).toBeDisabled();

  // Too long for the default model: the attachment comes back and the long-context model is offered.
  await page.getByLabel("Model", { exact: true }).selectOption(DEFAULT);
  await page.getByRole("button", { name: "Send" }).click();
  await expect(page.getByText(/With an attachment, gemma3:4b holds the most/)).toBeVisible();
  await expect(chip).toBeVisible();
  await expect(page.getByLabel("Message", { exact: true })).toHaveValue("Should I apply?");
  await page.getByRole("button", { name: "Try gemma3:4b" }).click();

  const list = page.getByRole("list", { name: "Messages" });
  await expect(list.getByText("It fits well.")).toBeVisible();
  await expect(chip).toHaveCount(0);
  await list.getByText("Job match: Senior Python Developer · Northwind").click();
  await expect(list.getByText(/Why it fits:\n- Five years of Python/)).toBeVisible();

  const sends = sent.filter((frame) => frame.type === "send");
  expect(sends.map((frame) => [frame.model, frame.public])).toEqual([
    [DEFAULT, false],
    ["gemma3:4b", false],
  ]);
  expect(sends[1]?.attachment).toMatchObject({
    kind: "job",
    title: "Senior Python Developer · Northwind",
    trimmed: false,
    text: expect.stringContaining("Cover letter (Application: Senior Python Developer):"),
  });
});

test("Ask in Chat attaches today's top matches as a short list", async ({ page }) => {
  const sent = await loadedWithChat(page, () => undefined);
  await page.getByRole("button", { name: "Ask in Chat about the top 2" }).click();
  const chip = page.getByRole("group", { name: "Attachment" });
  await expect(chip.getByText("Today's top matches: Today's top 2 (2026-12-01)")).toBeVisible();
  await chip.getByRole("button", { name: "Remove the attachment" }).click();
  await expect(chip).toHaveCount(0);
  expect(sent).toEqual([]);

  await page.getByRole("navigation", { name: "Main" }).getByRole("link", { name: "Jobs" }).click();
  const guides = page.getByRole("region", { name: "Study guides" });
  await guides.getByText("devquiz", { exact: true }).click();
  await guides.getByRole("button", { name: "Ask in Chat" }).click();
  await expect(page.getByRole("group", { name: "Attachment" })).toContainText(
    "Study guide: devquiz",
  );
});

test("I applied on a match proposes a note, and a job already logged is explained", async ({
  page,
}) => {
  await signedIn(page);
  let socket: WebSocketRoute | null = null;
  await fakeSocket(page, (frame, ws) => {
    socket = ws;
    if (frame.type === "read") ws.send(JSON.stringify(CARD));
  });
  const career: Record<string, unknown>[] = [];
  await page.routeWebSocket("**/api/career/ws", (ws) => {
    ws.onMessage((message) => {
      const frame = JSON.parse(String(message)) as Record<string, unknown>;
      career.push(frame);
      if (frame.job_id === "a")
        ws.send(
          JSON.stringify({
            type: "approval_needed",
            approval: {
              ...CARD.approval,
              approval_id: "c".repeat(32),
              agent_id: "career",
              tool: "obsidian.create_note",
              risk_tier: "R1",
            },
          }),
        );
      if (frame.job_id === "b")
        ws.send(JSON.stringify({ type: "refused", code: "already_logged", detail: "" }));
    });
  });
  await page.goto("/jobs/");
  await page.getByRole("button", { name: "Load today's matches" }).click();
  await expect(page.getByRole("button", { name: "Approve with passkey" })).toBeVisible();
  (socket as WebSocketRoute | null)?.send(
    JSON.stringify({
      type: "result",
      approval_id: CARD.approval.approval_id,
      tool: "jobfinder.read",
      result: RESULT,
    }),
  );
  const all = page.getByRole("region", { name: "All matches" });
  await all.getByText("Senior Python Developer", { exact: true }).click();
  await all.getByRole("button", { name: "I applied" }).first().click();
  await expect(page.getByRole("heading", { name: "Log this application?" })).toBeVisible();
  expect(career).toEqual([
    {
      type: "log",
      company: "Northwind",
      role: "Senior Python Developer",
      link: "https://jobs.example/a",
      location: "Remote, Canada",
      score: 88,
      job_id: "a",
    },
  ]);

  await all.getByText("Frontend Developer", { exact: true }).click();
  await all.getByRole("button", { name: "I applied" }).nth(1).click();
  await expect(all.getByText("This job is already logged.")).toBeVisible();
});
