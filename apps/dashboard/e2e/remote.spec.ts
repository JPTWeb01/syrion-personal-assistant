/**
 * The dashboard on the relay's origin, at phone size (ADR-0026). The relay and the PC are faked in
 * `fake-relay.ts`; the page, its crypto and the passkeys are real (a CDP virtual authenticator).
 */
import AxeBuilder from "@axe-core/playwright";
import { expect, test, type Page } from "@playwright/test";

import { FakeRelay, ORIGIN } from "./fake-relay";

// Chromium's fake microphone, for voice on the phone (ADR-0059).
test.use({
  permissions: ["microphone"],
  launchOptions: {
    args: ["--use-fake-device-for-media-stream", "--use-fake-ui-for-media-stream"],
  },
});

const NOW = Math.floor(Date.now() / 1000);

async function addAuthenticator(page: Page) {
  const cdp = await page.context().newCDPSession(page);
  await cdp.send("WebAuthn.enable");
  await cdp.send("WebAuthn.addVirtualAuthenticator", {
    options: {
      protocol: "ctap2",
      transport: "internal",
      hasResidentKey: true,
      hasUserVerification: true,
      isUserVerified: true,
      automaticPresenceSimulation: true,
    },
  });
}

async function noAxeViolations(page: Page) {
  const results = await new AxeBuilder({ page })
    .withTags(["wcag2a", "wcag2aa", "wcag21a", "wcag21aa", "wcag22aa"])
    .analyze();
  expect(results.violations).toEqual([]);
}

async function setUp(page: Page): Promise<FakeRelay> {
  const relay = new FakeRelay();
  await relay.install(page);
  await addAuthenticator(page);
  return relay;
}

/** Scan the QR code, make the passkey, check the code, confirm on the PC. */
async function pair(page: Page, relay: FakeRelay) {
  await page.goto(`${ORIGIN}/pair/#${relay.fragment}`);
  await expect(page).toHaveURL(`${ORIGIN}/pair/`); // the secret left the address bar
  await page.getByLabel("Name for this phone").fill("Pixel");
  await page.getByRole("button", { name: "Pair this phone" }).click();
  await expect(page.getByText("Type this code on your PC")).toBeVisible();
  const shown = await page.locator("p.font-mono").textContent();
  expect(shown).toBe(relay.code);
  await relay.confirm();
  await expect(page.getByText("“Pixel” is paired")).toBeVisible();
}

async function signIn(page: Page) {
  await page.getByRole("link", { name: "Sign in" }).click();
  await page.getByRole("button", { name: "Sign in" }).click();
  await expect(page.getByRole("heading", { name: "Your PC", exact: true })).toBeVisible();
}

function approval(id: string, risk_tier: "R1" | "R2" = "R1") {
  return {
    approval_id: id.repeat(32),
    operation_hash: "d".repeat(64),
    agent_id: "files",
    tool: "fs.write",
    target: "notes/today.md",
    params: { path: "notes/today.md" },
    scope: "One file, written once.",
    data_read: "Nothing.",
    data_written_or_sent: "12 bytes to notes/today.md.",
    destination: "This PC.",
    expected_result: "The file exists.",
    risks: "Overwrites the file.",
    risk_tier,
    reversible: true,
    created_at: NOW,
    expires_at: NOW + 3600,
    provenance: { conversation_id: null, sources_read: [] },
  };
}

test("pairing shows the code, then signs in to the PC online", async ({ page }) => {
  const relay = await setUp(page);
  relay.approvals = [approval("a")];
  await page.goto(`${ORIGIN}/pair/#${relay.fragment}`);
  await expect(page.getByLabel("Name for this phone")).toBeVisible();
  await noAxeViolations(page);

  await page.getByLabel("Name for this phone").fill("Pixel");
  await page.getByRole("button", { name: "Pair this phone" }).click();
  await expect(page.getByText("Type this code on your PC")).toBeVisible();
  expect(await page.locator("p.font-mono").textContent()).toBe(relay.code);
  await noAxeViolations(page);
  await relay.confirm();
  await expect(page.getByText("“Pixel” is paired")).toBeVisible();

  await signIn(page);
  await expect(page.getByText("PC online")).toBeVisible();
  await expect(page.getByRole("link", { name: /Approvals/ }).first()).toBeVisible();
  // The phone's nav only has what works through the relay.
  await expect(page.getByRole("link", { name: "Audit" })).toHaveCount(0);
  await noAxeViolations(page);
});

test("a link without a valid secret says so", async ({ page }) => {
  await setUp(page);
  await page.goto(`${ORIGIN}/pair/#not-a-code`);
  await expect(page.getByText("This link isn't a pairing code")).toBeVisible();
  await noAxeViolations(page);
});

test("an unpaired phone is told to pair from the PC", async ({ page }) => {
  await setUp(page);
  await page.goto(`${ORIGIN}/`);
  await expect(page.getByText("This phone isn't paired")).toBeVisible();
  await page.goto(`${ORIGIN}/login/`);
  await expect(page.getByText("Pair it from Settings on your PC's dashboard.")).toBeVisible();
  await noAxeViolations(page);
});

test("approvals are listed and denied through the PC", async ({ page }) => {
  const relay = await setUp(page);
  relay.approvals = [approval("a")];
  await pair(page, relay);
  await signIn(page);

  await page.goto(`${ORIGIN}/approvals/`);
  await expect(page.getByText("notes/today.md").first()).toBeVisible();
  await noAxeViolations(page);
  await page.getByRole("button", { name: "Deny…" }).click();
  await page.getByRole("button", { name: "Deny request" }).click();
  await expect(page.getByText("Denied fs.write on notes/today.md.")).toBeVisible();
  await expect(page.getByRole("button", { name: "Deny…" })).toHaveCount(0);
  expect(relay.received.map((m) => m.type)).toContain("approvals.deny");
  expect(relay.approvals).toEqual([]);
});

test("an R1 request is approved from the phone with its passkey", async ({ page }) => {
  const relay = await setUp(page);
  relay.approvals = [approval("a")];
  await pair(page, relay);
  await signIn(page);

  await page.goto(`${ORIGIN}/approvals/`);
  await page.getByRole("button", { name: "Approve 1 with passkey" }).click();
  await expect(page.getByText("Approved 1 request from files.")).toBeVisible();
  expect(relay.received.map((m) => m.type)).toContain("approvals.approve");
});

test("a high-risk request is approved on the PC unless the PC allows phones", async ({ page }) => {
  const relay = await setUp(page);
  relay.approvals = [approval("a", "R2")];
  await pair(page, relay);
  await signIn(page);

  await page.goto(`${ORIGIN}/approvals/`);
  await expect(page.getByText("Approve this on your PC.")).toBeVisible();
  await expect(page.getByRole("button", { name: /with passkey/ })).toHaveCount(0);
  await expect(page.getByRole("button", { name: "Deny…" })).toBeVisible(); // deny still works
  await noAxeViolations(page);

  relay.remoteR2 = true;
  await relay.putStatus();
  await page.reload();
  await expect(page.getByRole("button", { name: "Approve 1 with passkey" })).toBeVisible();
});

test("an unverified site pauses approve and resume, but deny and stop work", async ({ page }) => {
  const relay = await setUp(page);
  relay.siteVerified = false;
  relay.approvals = [approval("a"), approval("b")];
  await pair(page, relay);
  await signIn(page);

  await page.goto(`${ORIGIN}/approvals/`);
  await expect(page.getByText("approving and resuming from this phone are paused")).toBeVisible();
  await noAxeViolations(page);
  await page.getByRole("button", { name: "Approve 2 with passkey" }).click();
  await expect(page.getByText("Your PC hasn't confirmed this site")).toBeVisible();
  expect(relay.received.map((m) => m.type)).not.toContain("approvals.approve");

  await page.getByRole("button", { name: "Deny…" }).first().click();
  await page.getByRole("button", { name: "Deny request" }).click();
  await expect(page.getByText("Denied fs.write on notes/today.md.")).toBeVisible();

  await page.getByRole("button", { name: "Stop", exact: true }).click();
  await expect(page.getByRole("heading", { name: "Emergency stop is on" })).toBeVisible();
});

test("Stop engages the PC's emergency stop", async ({ page }) => {
  const relay = await setUp(page);
  await pair(page, relay);
  await signIn(page);

  await page.getByRole("button", { name: "Stop", exact: true }).click();
  await expect(page.getByRole("heading", { name: "Emergency stop is on" })).toBeVisible();
  expect(relay.received.map((m) => m.type)).toContain("stop.engage");
  await noAxeViolations(page);
});

test("chat goes to the PC and its reply comes back", async ({ page }) => {
  const relay = await setUp(page);
  await pair(page, relay);
  await signIn(page);

  await page.goto(`${ORIGIN}/chat/`);
  await expect(page.getByText("Saved chats are on your PC's dashboard")).toBeVisible();
  await page.getByRole("textbox", { name: "Message" }).fill("Hi Syrion");
  await page.getByRole("button", { name: "Send", exact: true }).click();
  await expect(page.getByText("Hello from your PC.")).toBeVisible();
  const chat = relay.received.find((m) => m.type === "chat");
  expect(chat?.frame).toMatchObject({ type: "send", content: "Hi Syrion" });
  await noAxeViolations(page);
});

/** Silence as a WAV, standing in for the PC's compressed voice: the browser decodes either. */
function silence(seconds: number, rate = 22050): Uint8Array {
  const samples = Math.round(seconds * rate);
  const wav = Buffer.alloc(44 + samples * 2);
  wav.write("RIFF", 0);
  wav.writeUInt32LE(36 + samples * 2, 4);
  wav.write("WAVEfmt ", 8);
  wav.writeUInt32LE(16, 16);
  wav.writeUInt16LE(1, 20);
  wav.writeUInt16LE(1, 22);
  wav.writeUInt32LE(rate, 24);
  wav.writeUInt32LE(rate * 2, 28);
  wav.writeUInt16LE(2, 32);
  wav.writeUInt16LE(16, 34);
  wav.write("data", 36);
  wav.writeUInt32LE(samples * 2, 40);
  return new Uint8Array(wav);
}

test.describe("voice on the phone (ADR-0059)", () => {
  test("Talk records with the phone's microphone and the PC hears it", async ({ page }) => {
    const relay = await setUp(page);
    relay.voice = { words: "Show my tasks for today", spoken: silence(0.3) };
    // Chromium fetches a worklet outside Playwright's routes: the same file, through the page's.
    await page.addInitScript(() => {
      const add = AudioWorklet.prototype.addModule;
      AudioWorklet.prototype.addModule = async function (url, options) {
        const code = await (await fetch(url)).text();
        const blob = new Blob([code], { type: "text/javascript" });
        return add.call(this, URL.createObjectURL(blob), options);
      };
    });
    await pair(page, relay);
    await signIn(page);

    await page.goto(`${ORIGIN}/chat/`);
    const box = page.getByLabel("Message", { exact: true });
    await page.getByRole("button", { name: /^Talk/ }).click();
    // Long enough for more than one part of 22 KiB (about 1.4 seconds each).
    await page.waitForTimeout(3000);
    await page.getByRole("button", { name: "Stop recording" }).click();
    await expect(box).toHaveValue("Show my tasks for today");
    // One recording, at 16 kHz and a byte a sample, sent in parts of at most 22 KiB.
    expect(relay.heard).toHaveLength(1);
    expect(relay.heard[0]!.length).toBeGreaterThan(22 * 1024);
    const hears = relay.received.filter((m) => m.type === "voice.hear");
    expect(hears.length).toBeGreaterThan(1);
    expect(new Set(hears.map((m) => m.clip)).size).toBe(1);
    expect(relay.received.some((m) => m.type === "chat")).toBe(false);
    await noAxeViolations(page);
  });

  test("Read aloud plays the PC's voice on the phone", async ({ page }) => {
    const relay = await setUp(page);
    relay.voice = { words: "", spoken: silence(0.3) };
    await pair(page, relay);
    await signIn(page);

    await page.goto(`${ORIGIN}/chat/`);
    await page.getByLabel("Message", { exact: true }).fill("Hi Syrion");
    await page.getByRole("button", { name: "Send", exact: true }).click();
    const messages = page.getByRole("list", { name: "Messages" });
    await expect(messages.getByText("Hello from your PC.")).toBeVisible();
    await messages.getByRole("button", { name: "Read aloud" }).click();
    // Both parts of the piece come from the PC before it plays.
    await expect.poll(() => relay.received.filter((m) => m.type === "voice.part").length).toBe(1);
    expect(relay.spoken).toEqual([{ text: "Hello from your PC.", format: "opus" }]);
    await expect(messages.getByRole("button", { name: "Read aloud" })).toBeVisible();
    await expect(page.getByText("Part of the spoken reply was lost")).toHaveCount(0);
  });

  test("a PC too old for voice on the phone shows no voice buttons", async ({ page }) => {
    const relay = await setUp(page);
    await pair(page, relay);
    await signIn(page);

    await page.goto(`${ORIGIN}/chat/`);
    await expect(page.getByText("Saved chats are on your PC's dashboard")).toBeVisible();
    await expect(page.getByRole("button", { name: /^Talk/ })).toHaveCount(0);
    await expect(page.getByRole("button", { name: /Hands-free/ })).toHaveCount(0);
  });

  test("the phone's Settings has its voice choices", async ({ page }) => {
    const relay = await setUp(page);
    relay.voice = { words: "", spoken: silence(1) };
    await pair(page, relay);
    await signIn(page);

    await page.goto(`${ORIGIN}/settings/`);
    await expect(page.getByRole("heading", { name: "Voice" })).toBeVisible();
    await expect(
      page.getByText(/This phone's microphone and speaker, your PC's voice/),
    ).toBeVisible();
    await noAxeViolations(page);
  });
});

test("a PC that stopped checking in shows as offline", async ({ page }) => {
  const relay = await setUp(page);
  relay.statusAge = 600;
  await pair(page, relay);
  await signIn(page);
  await expect(page.getByText("Your PC is offline")).toBeVisible();
  await expect(page.getByText("PC offline")).toBeVisible();
  await noAxeViolations(page);
});

test("a phone the PC revoked is told to forget and re-pair", async ({ page }) => {
  const relay = await setUp(page);
  await pair(page, relay);
  await signIn(page);
  relay.revoked = true;

  await page.goto(`${ORIGIN}/approvals/`);
  await expect(page.getByText("This phone was unpaired")).toBeVisible();
  await page.getByRole("link", { name: "Open Settings" }).click();
  await expect(page.getByText("Pixel")).toBeVisible();
  await noAxeViolations(page);
  await page.getByRole("button", { name: "Forget this phone" }).click();
  await page
    .getByRole("group", { name: "Confirm forgetting this phone" })
    .getByRole("button", { name: "Forget this phone" })
    .click();
  await expect(page.getByText("Not paired.")).toBeVisible();
});

test("a signed-out session goes back to sign in", async ({ page }) => {
  const relay = await setUp(page);
  await pair(page, relay);
  await signIn(page);
  await page.getByRole("button", { name: /Sign out/ }).click();
  await page.goto(`${ORIGIN}/approvals/`);
  await expect(
    page
      .getByRole("button", { name: "Sign in" })
      .or(page.getByRole("link", { name: "Sign in" }))
      .first(),
  ).toBeVisible();
  expect(relay.received.filter((m) => m.type === "approvals.list")).toEqual([]);
});

// -- Jobs on the phone (ADR-0031, part 8a-1b) ----------------------------------------------------

function job(id: string, fields: Record<string, unknown> = {}) {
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

const JOBS_REPO = "C:\Users\me\job-finder";

test("the phone loads job matches in pages after approving with its passkey", async ({ page }) => {
  const relay = await setUp(page);
  relay.jobs = {
    repo: JOBS_REPO,
    enabled: true,
    header: {
      fetched: true,
      fetch_problem: null,
      commit: "1".repeat(40),
      committed: "2026-12-01T11:04:00+00:00",
      skipped: 0,
      brief: { date: "2026-12-01", new: 2, top: ["a", "b"] },
      report: {
        date: "2026-12-01",
        lesson: { topic: "PDF export (pamangan.com)", text: "The frontend makes PDFs." },
        search: null,
        trimmed: true,
      },
    },
    guides: [
      [
        {
          project: "devquiz",
          note: "AI wrote it.",
          sections: [{ title: "What it is", text: "A quiz API." }],
        },
      ],
      [
        {
          project: "pamangan.com",
          note: "",
          sections: [{ title: "How it works", text: "Recipes from AI." }],
          trimmed: true,
        },
      ],
    ],
    pages: [
      [
        job("a", {
          title: "Senior Python Developer",
          company: "Northwind",
          score: 88,
          letter_subject: "Application: Senior Python Developer",
          letter: `Dear Northwind team,\n\nI build things.${" More.".repeat(600)}`,
          trimmed: true,
        }),
      ],
      [job("b", { title: "Frontend Developer", company: "Contoso", score: 61 })],
      // Enough pages that the phone asks for several at once.
      ...["c", "d", "e", "f", "g"].map((id) => [job(id, { score: 40, eligible: false })]),
    ],
  };
  await pair(page, relay);
  await signIn(page);

  await page.getByRole("navigation", { name: "Main" }).getByRole("link", { name: "Jobs" }).click();
  await expect(page.getByText(JOBS_REPO)).toBeVisible();
  await page.getByRole("button", { name: "Load today's matches" }).click();
  await expect(page.getByRole("heading", { name: "Read Job Finder's matches?" })).toBeVisible();
  await page.getByRole("button", { name: "Approve with passkey" }).click();
  // Once approved, the card gives way to the wait, and Load can't restart it.
  await expect(page.getByText("Approved. Loading your matches…")).toBeVisible();
  await expect(page.getByRole("button", { name: "Load today's matches" })).toBeDisabled();

  const brief = page.getByRole("region", { name: "Today's brief" });
  await expect(brief.getByText("found 2 matches you're eligible for")).toBeVisible();
  await expect(brief.getByText("Senior Python Developer")).toBeVisible();
  await expect(page.getByRole("heading", { name: "Read Job Finder's matches?" })).toBeHidden();

  const all = page.getByRole("region", { name: "All matches" });
  await all.getByText("Senior Python Developer", { exact: true }).click();
  await expect(all.getByText("Dear Northwind team,")).toBeVisible();
  await expect(all.getByText("Part of this match was too long")).toBeVisible();
  await expect(all.getByText("Frontend Developer")).toBeVisible();

  // The report's lesson and the study guides came too (8a-2a).
  const lesson = page.getByRole("region", { name: /Today's lesson/ });
  await expect(lesson.getByText("The frontend makes PDFs.")).toBeVisible();
  await expect(lesson.getByText("Part of this report was too long")).toBeVisible();
  const guides = page.getByRole("region", { name: "Study guides" });
  await guides.getByText("pamangan.com", { exact: true }).click();
  await expect(guides.getByText("Recipes from AI.")).toBeVisible();
  await expect(guides.getByText("The rest of this guide was too long")).toBeVisible();
  await expect(guides.getByText("devquiz", { exact: true })).toBeVisible();
  await noAxeViolations(page);

  const asked = relay.received.map((m) => m.type);
  expect(asked).toEqual(expect.arrayContaining(["jobs.read", "jobs.state", "jobs.done"]));
  const pages = relay.received.filter((m) => m.type === "jobs.page").map((m) => m.page);
  expect(pages.sort()).toEqual([0, 1, 2, 3, 4, 5, 6]);
  const guidePages = relay.received.filter((m) => m.type === "jobs.guide").map((m) => m.page);
  expect(guidePages.sort()).toEqual([0, 1]);
  // Requests sent together still reach the PC in order, so none was dropped as a replay.
  expect(relay.replayed).toBe(0);
  await expect(page.getByText("Approved. Loading your matches…")).toBeHidden();

  // Home shows the same brief from memory, without another approval.
  await page.getByRole("navigation", { name: "Main" }).getByRole("link", { name: "Home" }).click();
  await expect(page.getByText("2 matches on 2026-12-01")).toBeVisible();

  // Ask in Chat (ADR-0032): the match goes to the PC with the message, cut to fit one envelope.
  await page.getByRole("navigation", { name: "Main" }).getByRole("link", { name: "Jobs" }).click();
  await all.getByText("Senior Python Developer", { exact: true }).click();
  await all.getByRole("button", { name: "Ask in Chat" }).click();
  await expect(page.getByRole("group", { name: "Attachment" })).toContainText(
    "Job match: Senior Python Developer · Northwind",
  );
  const message = page.getByRole("textbox", { name: "Message" });
  // A message this long leaves no room for the attachment: nothing is sent.
  await message.fill("€".repeat(8000));
  await page.getByRole("button", { name: "Send", exact: true }).click();
  await expect(page.getByText("Your message leaves no room for the attachment")).toBeVisible();
  expect(relay.received.filter((m) => m.type === "chat")).toEqual([]);

  await message.fill(`Should I apply? ${"€".repeat(7000)}`);
  await page.getByRole("button", { name: "Send", exact: true }).click();
  await expect(page.getByText("Hello from your PC.")).toBeVisible();
  const chat = relay.received.find((m) => m.type === "chat");
  const frame = chat?.frame as { public: boolean; attachment: Record<string, unknown> };
  expect(frame.public).toBe(false);
  expect(frame.attachment).toMatchObject({ kind: "job", trimmed: true });
  expect(String(frame.attachment.text)).toContain("Senior Python Developer at Northwind");
  expect(new TextEncoder().encode(JSON.stringify(frame)).length).toBeLessThanOrEqual(24 * 1024);
});

test("discarding the phone's jobs card cancels it on the PC", async ({ page }) => {
  const relay = await setUp(page);
  relay.jobs = { repo: JOBS_REPO, enabled: true, header: {}, pages: [[]] };
  await pair(page, relay);
  await signIn(page);
  await page.goto(`${ORIGIN}/jobs/`);
  await page.getByRole("button", { name: "Load today's matches" }).click();
  await page.getByRole("button", { name: "Discard" }).click();
  await expect(page.getByText("The request was discarded. Nothing was read.")).toBeVisible();
  expect(relay.received.map((m) => m.type)).toContain("jobs.cancel");
  expect(relay.approvals).toEqual([]);
});

test("a PC too old for Jobs on the phone says to restart Syrion", async ({ page }) => {
  const relay = await setUp(page);
  await pair(page, relay);
  await signIn(page);
  await page.goto(`${ORIGIN}/jobs/`);
  await expect(page.getByText("Restart Syrion on the PC")).toBeVisible();
});

test("the phone shows the brief only while the PC allows it", async ({ page }) => {
  const relay = await setUp(page);
  await pair(page, relay);
  await signIn(page);
  const brief = page.getByRole("region", { name: "Morning brief" });
  await expect(brief.getByRole("alert")).toContainText("Also on my phone");
  relay.brief = {
    day: "2026-12-02",
    built_at: NOW,
    trimmed: true,
    jobs: { state: "off", new: 0, top: [] },
    inbox: { state: "ok", count: 1, more: false, notes: ["Groceries"] },
    projects: { state: "ok", items: [], more: false },
    deadlines: {
      state: "ok",
      more: false,
      later: 0,
      items: [{ date: "2026-12-03", name: "Phone plan", days: 0, level: "soon" }],
    },
  };
  await brief.getByRole("button", { name: "Refresh" }).click();
  await expect(brief.getByText("Groceries")).toBeVisible();
  const banner = page.getByRole("region", { name: "1 deadline is due this week" });
  await expect(banner).toContainText("Phone plan: today (2026-12-03)");
  await expect(brief.getByText("Turn it on in Settings on the PC.")).toBeVisible();
  await expect(brief.getByText(/the whole brief is on the PC/)).toBeVisible();
  expect(relay.briefAsks).toEqual([{ refresh: false }, { refresh: true }]);
  await noAxeViolations(page);

  // Not in the phone's nav, but the address still answers.
  await page.goto(`${ORIGIN}/agents/`);
  await expect(page.getByText("The Agent center is on your PC's own dashboard.")).toBeVisible();
});
