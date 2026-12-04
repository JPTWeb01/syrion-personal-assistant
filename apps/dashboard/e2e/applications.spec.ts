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
  jobs: true,
  study_folder: "02_Areas/Career/Study",
  study_folder_ready: false,
  plan: null,
  prep_folder: "02_Areas/Career/Interviews",
  prep_folder_ready: false,
  prep: null,
};

const PLAN = {
  day: "2026-12-03",
  week: "2026-W49",
  since: "2026-11-27",
  considered: 12,
  recent: 12,
  topics: [
    {
      name: "Kubernetes",
      matches: 7,
      why: "Most backend roles deploy with it.",
      steps: ["Run a cluster with kind", "Deploy the Syrion runtime to it"],
    },
    { name: "GraphQL", matches: 3, why: "", steps: [] },
  ],
  guides: ["syrion"],
  left_out: 0,
  by: "model",
  fallback: null,
  model: "gemma3:4b",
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

test("planning asks for approval, then shows the local model's topics", async ({ page }) => {
  await signedIn(page);
  let socket: WebSocketRoute | null = null;
  const sent = await fakeSocket(page, (frame, ws) => {
    socket = ws;
    if (frame.type === "plan") ws.send(JSON.stringify(card("career.read_gaps", "g")));
    if (frame.type === "save_plan")
      ws.send(
        JSON.stringify({ type: "refused", code: "no_study_folder", detail: "create it first" }),
      );
  });
  await page.goto("/applications/");
  const study = page.getByRole("region", { name: "Study plan" });
  await expect(study.getByText("no company, title or link", { exact: false })).toBeVisible();
  await study.getByRole("button", { name: "Plan this week" }).click();
  await expect(
    page.getByRole("heading", { name: "Read this week's job gaps for your study plan?" }),
  ).toBeVisible();
  expect(sent).toEqual([{ type: "plan" }]);

  // As if the card was just approved: counts only, then the plan.
  const ws = socket as WebSocketRoute | null;
  ws?.send(
    JSON.stringify({
      type: "result",
      approval_id: "g".repeat(32),
      tool: "career.read_gaps",
      result: { since: "2026-11-27", matches: 12, recent: 12 },
    }),
  );
  ws?.send(JSON.stringify({ type: "planning" }));
  await expect(study.getByText("Planning with the local model", { exact: false })).toBeVisible();
  ws?.send(JSON.stringify({ type: "plan", plan: PLAN }));
  const topics = study.getByRole("list").first();
  await expect(topics.getByText("Kubernetes", { exact: true })).toBeVisible();
  await expect(topics.getByText("7 of 12 matches")).toBeVisible();
  await expect(topics.getByText("Run a cluster with kind")).toBeVisible();
  await expect(study.getByText("Written by gemma3:4b on this PC", { exact: false })).toBeVisible();
  await expect(
    study.getByText("Create the 02_Areas/Career/Study folder in Obsidian first", { exact: false }),
  ).toBeVisible();

  await study.getByRole("button", { name: "Save as note" }).click();
  expect(sent.at(-1)).toEqual({ type: "save_plan" });
  await expect(page.getByText("Syrion never makes folders", { exact: false })).toBeVisible();

  const results = await new AxeBuilder({ page })
    .withTags(["wcag2a", "wcag2aa", "wcag21a", "wcag21aa", "wcag22aa"])
    .analyze();
  expect(results.violations).toEqual([]);
});

test("a plan without the local model says why, and Job Finder off hides the button", async ({
  page,
}) => {
  await signedIn(page, {
    ...STATUS,
    plan: {
      ...PLAN,
      by: "list",
      fallback: "unavailable",
      topics: [{ name: "Kubernetes", matches: 7, why: "", steps: [] }],
    },
  });
  await page.goto("/applications/");
  const study = page.getByRole("region", { name: "Study plan" });
  await expect(study.getByText("The local AI isn't running", { exact: false })).toBeVisible();
  await expect(study.getByRole("button", { name: "Plan again" })).toBeVisible();

  await page.unroute("**/api/career");
  await page.route("**/api/career", (route) => route.fulfill({ json: { ...STATUS, jobs: false } }));
  await page.reload();
  await expect(study.getByRole("button", { name: /Plan/ })).toHaveCount(0);
  await expect(study.getByRole("link", { name: "Jobs page" })).toHaveAttribute("href", "/jobs/");
});

const INTERVIEW = {
  path: `${FOLDER}/Initech - Backend Developer.md`,
  company: "Initech",
  role: "Backend Developer",
  status: "interview",
  applied: "2026-11-20",
  updated: "2026-12-02",
  link: "https://jobs.example/a",
  job_id: "a",
  follow_up: false,
};

const PREP = {
  path: INTERVIEW.path,
  company: "Initech",
  role: "Backend Developer",
  day: "2026-12-03",
  committed: "2026-12-03T08:00:00Z",
  job: {
    id: "a",
    title: "Backend Developer",
    company: "Initech",
    location: "Ottawa",
    url: "https://jobs.example/a",
    score: 82,
    company_summary: "Makes TPS reports.",
    facts: [{ fact: "Founded 1999", source: "https://initech.example" }],
    tech_stack: ["FastAPI", "Kubernetes"],
    why: [],
    gaps: ["No Kubernetes"],
    questions: [{ type: "technical", question: "Why FastAPI?", talking_points: ["Speed"] }],
    ask_them: ["How big is the team?"],
  },
  stack: [],
  guides_state: "ok",
  vault: true,
  projects: [
    {
      note: "03_Projects/Syrion.md",
      name: "Syrion",
      status: null,
      next: "Ship 8b-3",
      techs: ["FastAPI"],
    },
  ],
  guides: [{ project: "syrion", sections: ["FastAPI basics"] }],
  study: ["Kubernetes"],
};

test("Prepare on an interview from Job Finder shows its prep, and saving explains the folder", async ({
  page,
}) => {
  await signedIn(page);
  let socket: WebSocketRoute | null = null;
  const sent = await fakeSocket(page, (frame, ws) => {
    socket = ws;
    if (frame.type === "read") ws.send(JSON.stringify(card("career.read_applications", "r")));
    if (frame.type === "prep") ws.send(JSON.stringify(card("career.read_prep", "p")));
    if (frame.type === "save_prep")
      ws.send(
        JSON.stringify({ type: "refused", code: "no_interview_folder", detail: "create it" }),
      );
  });
  await page.goto("/applications/");
  await page.getByRole("button", { name: "Load your applications" }).click();
  const ws = () => socket as WebSocketRoute | null;
  await expect(page.getByRole("heading", { name: "Read your applications?" })).toBeVisible();
  ws()?.send(
    JSON.stringify({
      type: "result",
      approval_id: "r".repeat(32),
      tool: "career.read_applications",
      result: { applications: [INTERVIEW, ...ITEMS], more: false },
    }),
  );
  const list = page.getByRole("region", { name: "Your applications" });
  await expect(list.getByText("Backend Developer at Initech")).toBeVisible();
  // Both interviews can be prepared; this one has Job Finder's research.
  await expect(list.getByRole("button", { name: /Prepare for the interview/ })).toHaveCount(2);
  await list
    .getByRole("button", { name: "Prepare for the interview: Backend Developer at Initech" })
    .click();
  await expect(
    page.getByRole("heading", {
      name: "Read Job Finder's research and your project notes for this interview?",
    }),
  ).toBeVisible();
  expect(sent.at(-1)).toEqual({ type: "prep", path: INTERVIEW.path });

  // As if the card was just approved: the job id, then the prep.
  ws()?.send(
    JSON.stringify({
      type: "result",
      approval_id: "p".repeat(32),
      tool: "career.read_prep",
      result: { job_id: "a" },
    }),
  );
  ws()?.send(JSON.stringify({ type: "prep", prep: PREP }));
  const prep = page.getByRole("region", { name: /Interview prep/ });
  await expect(prep.getByText("Makes TPS reports.")).toBeVisible();
  await expect(prep.getByText("Why FastAPI?", { exact: false })).toBeVisible();
  await expect(prep.getByText("How big is the team?")).toBeVisible();
  await expect(prep.getByText("Syrion", { exact: true })).toBeVisible();
  await expect(prep.getByText("Guide syrion: FastAPI basics")).toBeVisible();
  await expect(prep.getByText("This week's study plan: Kubernetes")).toBeVisible();
  await expect(prep.getByRole("link", { name: "Open the posting" })).toHaveAttribute(
    "rel",
    /noopener/,
  );
  await expect(
    prep.getByText("Create the 02_Areas/Career/Interviews folder in Obsidian first", {
      exact: false,
    }),
  ).toBeVisible();

  await prep.getByRole("button", { name: "Save as note" }).click();
  expect(sent.at(-1)).toEqual({ type: "save_prep" });
  await expect(page.getByText("name it Interviews", { exact: false })).toBeVisible();

  const results = await new AxeBuilder({ page })
    .withTags(["wcag2a", "wcag2aa", "wcag21a", "wcag21aa", "wcag22aa"])
    .analyze();
  expect(results.violations).toEqual([]);
});

test("Prepare on an interview logged by hand asks for its stack and shows the matches", async ({
  page,
}) => {
  await signedIn(page);
  let socket: WebSocketRoute | null = null;
  const sent = await fakeSocket(page, (frame, ws) => {
    socket = ws;
    if (frame.type === "read") ws.send(JSON.stringify(card("career.read_applications", "r")));
    if (frame.type === "stack_prep") ws.send(JSON.stringify(card("career.read_stack_prep", "s")));
  });
  await page.goto("/applications/");
  await page.getByRole("button", { name: "Load your applications" }).click();
  const ws = () => socket as WebSocketRoute | null;
  await expect(page.getByRole("heading", { name: "Read your applications?" })).toBeVisible();
  ws()?.send(
    JSON.stringify({
      type: "result",
      approval_id: "r".repeat(32),
      tool: "career.read_applications",
      result: { applications: ITEMS, more: false },
    }),
  );
  const list = page.getByRole("region", { name: "Your applications" });
  const prepare = list.getByRole("button", {
    name: "Prepare for the interview: Data Engineer at Globex",
  });
  await prepare.click();
  await expect(prepare).toHaveAttribute("aria-expanded", "true");
  const box = list.getByRole("textbox", { name: /Tech stack for this job/ });
  const find = list.getByRole("button", { name: "Find my matches" });

  // Nothing typed: the page says so and sends nothing.
  const before = sent.length;
  await find.click();
  await expect(list.getByRole("alert")).toHaveText("Type at least one tech, for example React.");
  expect(sent.length).toBe(before);

  await box.fill(" Python ,  Apache   Spark,, SQL ");
  await find.click();
  await expect(
    page.getByRole("heading", { name: "Read your project notes for the tech stack you typed?" }),
  ).toBeVisible();
  expect(sent.at(-1)).toEqual({
    type: "stack_prep",
    path: ITEMS[0]!.path,
    stack: ["Python", "Apache Spark", "SQL"],
  });

  ws()?.send(
    JSON.stringify({
      type: "result",
      approval_id: "s".repeat(32),
      tool: "career.read_stack_prep",
      result: { stack: ["Python", "Apache Spark", "SQL"] },
    }),
  );
  ws()?.send(
    JSON.stringify({
      type: "prep",
      prep: {
        path: ITEMS[0]!.path,
        company: "Globex",
        role: "Data Engineer",
        day: "2026-12-04",
        committed: null,
        job: null,
        stack: ["Python", "Apache Spark", "SQL"],
        guides_state: "off",
        vault: true,
        projects: [
          {
            note: "03_Projects/Syrion.md",
            name: "Syrion",
            status: null,
            next: null,
            techs: ["Python", "SQL"],
          },
        ],
        guides: [],
        study: [],
      },
    }),
  );
  const prep = page.getByRole("region", { name: "Interview prep: Data Engineer at Globex" });
  await expect(prep.getByText("no company research is available", { exact: false })).toBeVisible();
  await expect(prep.getByText("Apache Spark", { exact: true })).toBeVisible();
  await expect(prep.getByText(": Python, SQL")).toBeVisible();
  await expect(
    prep.getByText("Job Finder is switched off in Settings", { exact: false }),
  ).toBeVisible();
  await expect(prep.getByRole("heading", { name: "Questions they may ask" })).toHaveCount(0);
  await expect(prep.getByRole("link", { name: "Open the posting" })).toHaveCount(0);
  await expect(prep.getByText("with empty sections", { exact: false })).toBeVisible();

  const results = await new AxeBuilder({ page })
    .withTags(["wcag2a", "wcag2aa", "wcag21a", "wcag21aa", "wcag22aa"])
    .analyze();
  expect(results.violations).toEqual([]);
});
