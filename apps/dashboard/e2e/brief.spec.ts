/** The morning brief, its switches and the Agent center on the PC (ADR-0036). */
import AxeBuilder from "@axe-core/playwright";
import { expect, test, type Page } from "@playwright/test";

const NOW = Math.floor(Date.now() / 1000);

const SESSION = {
  created_at: NOW,
  expires_at: NOW + 3600,
  idle_expires_at: NOW + 900,
  passkey_id: "0".repeat(32),
  passkey_label: "Test PC",
};

const BRIEF = {
  day: "2026-12-02",
  built_at: NOW,
  jobs: {
    state: "ok",
    code: null,
    date: "2026-12-01",
    new: 2,
    committed: "2026-12-01T11:04:00+00:00",
    top: [
      {
        id: "a",
        title: "Senior Python Developer",
        company: "Northwind",
        score: 88,
        url: "https://jobs.example/a",
      },
      { id: "b", title: "Frontend Developer", company: "Contoso", score: 61, url: null },
    ],
  },
  inbox: {
    state: "ok",
    code: null,
    count: 2,
    more: false,
    notes: ["Call the dentist", "Ideas"],
    suggested: 1,
  },
  projects: {
    state: "ok",
    code: null,
    more: false,
    items: [
      { note: "03_Projects/Syrion.md", name: "Syrion", status: "active", next: "Agent center" },
      { note: "03_Projects/DevQuiz.md", name: "DevQuiz", status: null, next: null },
    ],
  },
  deadlines: {
    state: "ok",
    code: null,
    more: false,
    later: 2,
    items: [
      { date: "2026-11-30", name: "Car registration", days: -2, level: "overdue" },
      { date: "2026-12-05", name: "Phone plan", days: 3, level: "soon" },
      { date: "2026-12-31", name: "Gym", days: 29, level: "ahead" },
    ],
  },
};

const SWITCHES = [
  {
    name: "jobs",
    label: "Job Finder",
    description: "Read matches",
    on: true,
    until: NOW + 86400 * 90,
    expired: false,
  },
  {
    name: "inbox",
    label: "Phone inbox",
    description: "List the inbox",
    on: false,
    until: null,
    expired: true,
  },
  {
    name: "projects",
    label: "Project notes",
    description: "Read Next",
    on: false,
    until: null,
    expired: false,
  },
  {
    name: "deadlines",
    label: "Deadlines",
    description: "Read dates and names, never amounts",
    on: false,
    until: null,
    expired: false,
  },
  {
    name: "phone",
    label: "Also on my phone",
    description: "Show on the phone",
    on: false,
    until: null,
    expired: false,
  },
];

const AGENTS = [
  {
    id: "jobs",
    name: "Jobs",
    description: "Reads Job Finder's matches.",
    tools: ["jobfinder.read"],
    reads: [],
    status: "waiting",
    pending: 1,
    last_active: NOW - 60,
    counts: { executed: 3, pending: 1 },
    errors: 0,
    recent: [
      { at: NOW - 60, kind: "approval", tool: "jobfinder.read", status: "pending", reason: null },
    ],
  },
  {
    id: "brief",
    name: "Morning brief",
    description: "Builds the brief.",
    tools: [],
    reads: ["Morning brief switches"],
    status: "idle",
    pending: 0,
    last_active: NOW - 30,
    counts: { built: 1, refused: 1 },
    errors: 1,
    recent: [
      { at: NOW - 30, kind: "brief", tool: null, status: "built", reason: null },
      { at: NOW - 40, kind: "refused", tool: "files.read", status: "not_allowed", reason: null },
    ],
  },
];

async function noAxeViolations(page: Page) {
  const results = await new AxeBuilder({ page })
    .withTags(["wcag2a", "wcag2aa", "wcag21a", "wcag21aa", "wcag22aa"])
    .analyze();
  expect(results.violations).toEqual([]);
}

async function signedIn(page: Page) {
  const calls: string[] = [];
  await page.route("**/api/auth/session", (route) => route.fulfill({ json: SESSION }));
  await page.route("**/api/approvals", (route) => route.fulfill({ json: [] }));
  await page.route("**/api/agents", (route) => route.fulfill({ json: { agents: AGENTS } }));
  await page.route("**/api/brief", (route) => {
    calls.push("get");
    return route.fulfill({ json: BRIEF });
  });
  await page.route("**/api/brief/refresh", (route) => {
    calls.push("refresh");
    return route.fulfill({ json: { ...BRIEF, inbox: { ...BRIEF.inbox, count: 3 } } });
  });
  return calls;
}

test("Home shows today's brief and Refresh builds it again", async ({ page }) => {
  const calls = await signedIn(page);
  await page.goto("/");
  const brief = page.getByRole("region", { name: "Morning brief" });
  await expect(brief.getByText("2 matches on 2026-12-01")).toBeVisible();
  const posting = brief.getByRole("link", { name: /Senior Python Developer · Northwind/ });
  await expect(posting).toHaveAttribute("href", "https://jobs.example/a");
  await expect(posting).toHaveAttribute("rel", "noopener noreferrer nofollow");
  await expect(brief.getByText("2 notes waiting in 00_Inbox/Mobile")).toBeVisible();
  await expect(brief.getByText("Call the dentist")).toBeVisible();
  // Sorting stays on the Notes page; the brief only counts today's suggestions (ADR-0038).
  await expect(brief.getByText("1 note has a suggested folder.")).toBeVisible();
  await expect(brief.getByRole("link", { name: "Sort them on the Notes page" })).toHaveAttribute(
    "href",
    "/notes/#inbox",
  );
  await expect(brief.getByRole("listitem").filter({ hasText: "Syrion" })).toHaveText(
    "Syrion: Agent center",
  );
  await expect(brief.getByText("no open Next item")).toBeVisible();
  const deadlines = brief.getByRole("region", { name: "Upcoming deadlines" });
  await expect(deadlines.getByRole("listitem").filter({ hasText: "Gym" })).toContainText(
    "in 29 days",
  );
  await expect(deadlines.getByText("2 more lines are further out.")).toBeVisible();
  const banner = page.getByRole("region", { name: "1 deadline is overdue" });
  await expect(banner.getByRole("listitem")).toHaveText([
    "Car registration: overdue by 2 days (2026-11-30)",
    "Phone plan: in 3 days (2026-12-05)",
  ]);
  await noAxeViolations(page);

  await brief.getByRole("button", { name: "Refresh" }).click();
  await expect(brief.getByText("3 notes waiting in 00_Inbox/Mobile")).toBeVisible();
  expect(calls).toEqual(["get", "refresh"]);
});

test("a section that is off says where to turn it on", async ({ page }) => {
  await signedIn(page);
  await page.route("**/api/brief", (route) =>
    route.fulfill({
      json: {
        ...BRIEF,
        jobs: { state: "unavailable", code: "not_set", new: 0, top: [] },
        inbox: { state: "off", count: 0, more: false, notes: [] },
        projects: { state: "error", items: [], more: false },
      },
    }),
  );
  await page.goto("/");
  const brief = page.getByRole("region", { name: "Morning brief" });
  await expect(brief.getByText("Job Finder isn't set on the PC.")).toBeVisible();
  await expect(brief.getByRole("link", { name: "Turn it on in Settings" })).toHaveAttribute(
    "href",
    "/settings/",
  );
  await expect(brief.getByText("Couldn't read this part today.")).toBeVisible();
});

test("without a renewals note the brief points to the Notes template, and shows no banner", async ({
  page,
}) => {
  await signedIn(page);
  await page.route("**/api/brief", (route) =>
    route.fulfill({
      json: {
        ...BRIEF,
        deadlines: { state: "unavailable", code: "no_note", items: [], more: false, later: 0 },
      },
    }),
  );
  await page.goto("/");
  const deadlines = page.getByRole("region", { name: "Upcoming deadlines" });
  await expect(deadlines).toContainText("There's no 02_Areas/Renewals.md in your vault yet.");
  await expect(deadlines.getByRole("link", { name: "Make it on the Notes page" })).toHaveAttribute(
    "href",
    "/notes/",
  );
  await expect(page.getByRole("region", { name: /overdue|due this week/ })).toHaveCount(0);
});

test("a brief from an older PC without deadlines still shows", async ({ page }) => {
  await signedIn(page);
  const older: Partial<typeof BRIEF> = { ...BRIEF };
  delete older.deadlines;
  await page.route("**/api/brief", (route) => route.fulfill({ json: older }));
  await page.goto("/");
  const brief = page.getByRole("region", { name: "Morning brief" });
  await expect(brief.getByText("2 notes waiting in 00_Inbox/Mobile")).toBeVisible();
  await expect(brief.getByRole("region", { name: "Upcoming deadlines" })).toHaveCount(0);
});

test("an emergency stop explains why no new brief is built", async ({ page }) => {
  await signedIn(page);
  await page.route("**/api/brief/refresh", (route) =>
    route.fulfill({ status: 423, json: { error: "stopped" } }),
  );
  await page.goto("/");
  const brief = page.getByRole("region", { name: "Morning brief" });
  await brief.getByRole("button", { name: "Refresh" }).click();
  await expect(brief.getByRole("alert")).toHaveText(
    "The emergency stop is on, so no new brief is built. Resume first.",
  );
});

test("Settings lists the brief's switches and turns one off at once", async ({ page }) => {
  await signedIn(page);
  let switches = SWITCHES;
  await page.route("**/api/sources", (route) => route.fulfill({ json: [] }));
  await page.route("**/api/brief/switches", (route) => route.fulfill({ json: { switches } }));
  await page.route("**/api/brief/switches/jobs/disable", (route) => {
    switches = SWITCHES.map((s) => (s.name === "jobs" ? { ...s, on: false, until: null } : s));
    return route.fulfill({ status: 204 });
  });
  await page.goto("/settings/");
  const card = page.getByRole("region", { name: "Morning brief" });
  await expect(card.getByText("Its 90 days ran out.")).toBeVisible();
  await expect(card.getByRole("switch", { name: "Brief, Deadlines: off" })).toBeVisible();
  const jobs = card.getByRole("switch", { name: "Brief, Job Finder: on" });
  await expect(jobs).toHaveAttribute("aria-checked", "true");
  await jobs.click();
  await expect(card.getByRole("switch", { name: "Brief, Job Finder: off" })).toBeVisible();
});

test("the Agent center shows each agent's tools, tasks and errors", async ({ page }) => {
  await signedIn(page);
  await page.goto("/agents/");
  await expect(page.getByText("Demo data")).toHaveCount(0);
  const jobs = page.getByRole("region", { name: "Jobs" });
  await expect(jobs.getByText("waiting for 1 approval")).toBeVisible();
  await expect(jobs.getByText("jobfinder.read").first()).toBeVisible();
  await expect(jobs.getByText("3 executed, 1 pending")).toBeVisible();
  const brief = page.getByRole("region", { name: "Morning brief" });
  await expect(brief.getByText("None. It can't propose any operation.")).toBeVisible();
  await expect(brief.getByText("Refused files.read")).toBeVisible();
  await expect(brief.getByText("not_allowed")).toBeVisible();

  // The How to use guide stays closed until opened, then says where and what to press.
  const step = jobs.getByText("Press Load today's matches and approve the card.");
  await expect(step).toBeHidden();
  await jobs.getByText("How to use Jobs").click();
  await expect(step).toBeVisible();
  await expect(jobs.getByRole("link", { name: "Jobs", exact: true })).toHaveAttribute(
    "href",
    "/jobs/",
  );
  await noAxeViolations(page);

  await page.goto("/");
  const summary = page.getByRole("region", { name: "Agents" });
  await expect(summary.getByText("waiting for 1 approval")).toBeVisible();
});

const WEBSITES = {
  state: "ok",
  code: null,
  total: 4,
  up: 3,
  unchecked: 0,
  items: [
    { host: "example.com", state: "down", cert_days: null, detail: "timeout", checked_at: NOW },
    { host: "example.org", state: "expiring", cert_days: 5, detail: null, checked_at: NOW },
    { host: "example.net", state: "soon", cert_days: 12, detail: null, checked_at: NOW },
  ],
};

test("the Websites section lists what needs a look, and a down site raises the banner", async ({
  page,
}) => {
  await signedIn(page);
  await page.route("**/api/brief", (route) =>
    route.fulfill({ json: { ...BRIEF, websites: WEBSITES } }),
  );
  await page.goto("/");
  const section = page.getByRole("region", { name: "Websites" });
  await expect(section.getByText("3 of 4 sites up")).toBeVisible();
  await expect(section.getByRole("listitem").filter({ hasText: "example.net" })).toContainText(
    "Padlock 12 days",
  );
  await expect(section.getByText("it didn't answer within 10 seconds")).toBeVisible();
  await expect(section.getByRole("link", { name: "on the Websites page" })).toHaveAttribute(
    "href",
    "/websites/",
  );
  const banner = page.getByRole("region", { name: "1 site is down" });
  await expect(banner.getByRole("listitem")).toHaveText([
    "example.com: it didn't answer within 10 seconds",
    "example.org: its padlock expires in 5 days",
  ]);
  await noAxeViolations(page);
});

test("a padlock 8 to 14 days out shows amber in the brief but raises no banner", async ({
  page,
}) => {
  await signedIn(page);
  const quiet = { ...WEBSITES, up: 4, items: [WEBSITES.items[2]] };
  await page.route("**/api/brief", (route) =>
    route.fulfill({ json: { ...BRIEF, websites: quiet } }),
  );
  await page.goto("/");
  await expect(page.getByRole("region", { name: "Websites" })).toContainText("4 of 4 sites up");
  await expect(page.getByRole("region", { name: /down|within 7 days/ })).toHaveCount(0);
});

const REVIEW = {
  state: "ok",
  code: null,
  week: "2026-W49",
  reviewed: true,
  remind: false,
  items: [
    { name: "Syrion", commits: 12, more: false },
    { name: "DevQuiz", commits: 0, more: false },
  ],
};

test("Projects this week shows names and counts, and links to the review", async ({ page }) => {
  await signedIn(page);
  await page.route("**/api/brief", (route) =>
    route.fulfill({ json: { ...BRIEF, review: REVIEW } }),
  );
  await page.goto("/");
  const section = page.getByRole("region", { name: "Projects this week" });
  await expect(section.getByRole("listitem")).toHaveText(["Syrion: 12 commits", "DevQuiz: quiet"]);
  await expect(section.getByRole("link", { name: "on the Notes page" })).toHaveAttribute(
    "href",
    "/notes/#projects",
  );
  await expect(page.getByRole("region", { name: /It's Monday/ })).toHaveCount(0);
  await noAxeViolations(page);
});

test("on Monday before a review, Home reminds the owner to review", async ({ page }) => {
  await signedIn(page);
  const monday = { ...REVIEW, week: null, reviewed: false, remind: true, items: [] };
  await page.route("**/api/brief", (route) =>
    route.fulfill({ json: { ...BRIEF, review: monday } }),
  );
  await page.goto("/");
  const reminder = page.getByRole("region", { name: "It's Monday: review your projects" });
  await expect(reminder).toBeVisible();
  await expect(reminder.getByRole("link", { name: "on the Notes page" })).toBeVisible();
  await expect(page.getByRole("region", { name: "Projects this week" })).toContainText(
    "Not reviewed yet this week.",
  );
  await noAxeViolations(page);
});

const APPLICATIONS = {
  state: "ok",
  code: null,
  total: 5,
  statuses: { applied: 3, interview: 1, offer: 0, rejected: 1, withdrawn: 0, other: 0 },
  follow_up: 2,
  more: false,
};

test("Applications shows counts by status only, and links to the page", async ({ page }) => {
  await signedIn(page);
  await page.route("**/api/brief", (route) =>
    route.fulfill({ json: { ...BRIEF, applications: APPLICATIONS } }),
  );
  await page.goto("/");
  const section = page.getByRole("region", { name: "Applications" });
  await expect(section).toContainText("5 applications: 3 applied, 1 interview, 1 rejected");
  await expect(section).toContainText("2 have been at applied for 14 days or more.");
  await expect(section.getByRole("link", { name: /Applications page/ })).toHaveAttribute(
    "href",
    "/applications/",
  );
  await noAxeViolations(page);
});

test("Applications without the folder says so", async ({ page }) => {
  await signedIn(page);
  const missing = { ...APPLICATIONS, state: "unavailable", code: "no_folder", total: 0 };
  await page.route("**/api/brief", (route) =>
    route.fulfill({ json: { ...BRIEF, applications: missing } }),
  );
  await page.goto("/");
  await expect(page.getByRole("region", { name: "Applications" })).toContainText(
    "no 02_Areas/Career/Applications folder",
  );
});

const STUDY = {
  state: "ok",
  code: null,
  week: "2026-W49",
  planned: true,
  remind: false,
  topics: ["Kubernetes", "GraphQL"],
};

test("Study this week shows topic names only, and links to the plan", async ({ page }) => {
  await signedIn(page);
  await page.route("**/api/brief", (route) => route.fulfill({ json: { ...BRIEF, study: STUDY } }));
  await page.goto("/");
  const section = page.getByRole("region", { name: "Study this week" });
  await expect(section.getByRole("listitem")).toHaveText(["Kubernetes", "GraphQL"]);
  await expect(section.getByRole("link", { name: "on the Applications page" })).toHaveAttribute(
    "href",
    "/applications/",
  );
  await expect(page.getByRole("region", { name: /plan your study/ })).toHaveCount(0);
  await noAxeViolations(page);
});

test("on Monday before a plan, Home reminds the owner to plan", async ({ page }) => {
  await signedIn(page);
  const monday = { ...STUDY, planned: false, remind: true, topics: [] };
  await page.route("**/api/brief", (route) => route.fulfill({ json: { ...BRIEF, study: monday } }));
  await page.goto("/");
  const reminder = page.getByRole("region", { name: "It's Monday: plan your study" });
  await expect(reminder).toBeVisible();
  await expect(reminder.getByRole("link", { name: "on the Applications page" })).toBeVisible();
  await expect(page.getByRole("region", { name: "Study this week" })).toContainText(
    "No plan yet this week.",
  );
  await noAxeViolations(page);
});

const REPOS = {
  state: "ok",
  code: null,
  checked: true,
  checked_at: NOW,
  total: 3,
  more: false,
  items: [
    {
      name: "Syrion app",
      changed: 3,
      untracked: 1,
      ahead: 2,
      unpushed: false,
      other_branch: true,
      stashes: 1,
      worktrees: 0,
    },
  ],
};

test("Repos needing attention shows names and counts only, and links to the page", async ({
  page,
}) => {
  await signedIn(page);
  await page.route("**/api/brief", (route) => route.fulfill({ json: { ...BRIEF, repos: REPOS } }));
  await page.goto("/");
  const section = page.getByRole("region", { name: "Repos needing attention" });
  await expect(section.getByRole("listitem")).toHaveText([
    "Syrion app3 changed, 1 untracked, 2 to push, on another branch, 1 stash",
  ]);
  await expect(section.getByRole("link", { name: "on the Developer page" })).toHaveAttribute(
    "href",
    "/developer/",
  );
  await noAxeViolations(page);
});

test("Repos before today's check, and with all clear, say so", async ({ page }) => {
  await signedIn(page);
  let repos: Record<string, unknown> = { ...REPOS, checked: false, checked_at: null, items: [] };
  await page.route("**/api/brief", (route) => route.fulfill({ json: { ...BRIEF, repos } }));
  await page.goto("/");
  const section = page.getByRole("region", { name: "Repos needing attention" });
  await expect(section).toContainText("Not checked today.");
  repos = { ...REPOS, items: [] };
  await page.reload();
  await expect(section).toContainText("All 3 repositories are clear.");
  // A check that found no repository to read never says "All 0 repositories are clear".
  repos = { ...REPOS, total: 0, items: [] };
  await page.reload();
  await expect(section).toContainText("Today's check found no repository it could read.");
  await expect(section).not.toContainText("All 0");
  await expect(section.getByRole("link", { name: "on the Developer page" })).toHaveAttribute(
    "href",
    "/developer/",
  );
  await noAxeViolations(page);
});
