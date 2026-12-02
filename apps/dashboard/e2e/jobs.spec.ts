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

async function signedIn(page: Page, repo: string | null = REPO) {
  await page.route("**/api/auth/session", (route) => route.fulfill({ json: SESSION }));
  await page.route("**/api/approvals", (route) => route.fulfill({ json: [] }));
  await page.route("**/api/jobs", (route) => route.fulfill({ json: { repo, enabled: true } }));
}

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
