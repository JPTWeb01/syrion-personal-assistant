import { execFileSync } from "node:child_process";

import { expect, test, type Page } from "@playwright/test";

import { RUNTIME_DIR, RUNTIME_ENV, RUNTIME_PORT } from "../playwright.config";

// One owner, one database: the steps build on each other.
test.describe.configure({ mode: "serial" });

/** Chrome's virtual authenticator: a platform passkey that always passes user verification. */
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

/** What the owner does at the PC: `uv run syrion passkey enroll`. */
function enrollmentCode(): string {
  const output = execFileSync("uv", ["run", "--locked", "syrion", "passkey", "enroll"], {
    cwd: RUNTIME_DIR,
    env: { ...process.env, ...RUNTIME_ENV },
    encoding: "utf8",
  });
  const match = /One-time code: (\S+)/.exec(output);
  if (!match?.[1]) throw new Error(`No code in: ${output}`);
  return match[1];
}

/** Test only: three reads and one delete, proposed as an agent would (tests/seed_approvals.py). */
function seedApprovals(): void {
  execFileSync("uv", ["run", "--locked", "python", "-m", "tests.seed_approvals"], {
    cwd: RUNTIME_DIR,
    env: { ...process.env, ...RUNTIME_ENV },
    encoding: "utf8",
  });
}

let page: Page;

test.beforeAll(async ({ browser }) => {
  page = await browser.newPage();
  await addAuthenticator(page);
});

test.afterAll(async () => {
  await page.close();
});

test("127.0.0.1 is sent to localhost, where passkeys work", async () => {
  await page.goto(`http://127.0.0.1:${RUNTIME_PORT}/login/`);
  await expect(page).toHaveURL(`http://localhost:${RUNTIME_PORT}/login/`);
});

test("the audit log asks a signed-out visitor to sign in", async () => {
  await page.goto("/audit/");
  await expect(page.getByText("Sign in to see the audit log")).toBeVisible();
  await expect(page.getByRole("table")).toHaveCount(0);
});

test("a wrong enrollment code is refused", async () => {
  await page.goto("/enroll/");
  await expect(page.getByRole("button", { name: "Create passkey" })).toBeEnabled();
  await page.getByLabel("One-time code").fill("AAAAA-AAAAA");
  await page.getByLabel("Name for this passkey").fill("Laptop");
  await page.getByRole("button", { name: "Create passkey" }).click();
  await expect(
    page.getByRole("alert").filter({ hasText: "That code is wrong, used or expired" }),
  ).toBeVisible();
});

test("a code from the CLI adds a passkey", async () => {
  const code = enrollmentCode();
  await page.goto("/enroll/");
  await expect(page.getByRole("button", { name: "Create passkey" })).toBeEnabled();
  await page.getByLabel("One-time code").fill(code);
  await page.getByLabel("Name for this passkey").fill("Laptop");
  await page.getByRole("button", { name: "Create passkey" }).click();
  await expect(page.getByText("Passkey “Laptop” added")).toBeVisible();
});

test("signing in opens the real audit log, and the chain verifies", async () => {
  // The link on the "added" card, not the header's.
  await page
    .getByRole("status")
    .filter({ hasText: "added" })
    .getByRole("link", { name: "Sign in" })
    .click();
  await expect(page).toHaveURL(/\/login\/$/);
  await expect(page.getByRole("button", { name: "Sign in" })).toBeEnabled();
  await page.getByRole("button", { name: "Sign in" }).click();
  await expect(page).toHaveURL(/\/audit\/$/);
  await expect(page.getByRole("button", { name: "Sign out" })).toBeVisible();

  const table = page.getByRole("table");
  for (const type of [
    "auth.enrollment_created",
    "auth.enrollment_refused",
    "auth.passkey_registered",
    "auth.login",
  ])
    await expect(table.getByText(type, { exact: true })).toBeVisible();

  await page.getByRole("button", { name: "Verify chain" }).click();
  await expect(page.getByText("Chain intact")).toBeVisible();
});

test("settings lists the passkey and won't revoke the only one", async () => {
  await page.goto("/settings/");
  const item = page.getByRole("listitem").filter({ hasText: "Laptop" });
  await expect(item.getByText("This session")).toBeVisible();
  await expect(item.getByRole("button", { name: "Revoke" })).toBeDisabled();
});

test("settings explains how to set up the relay before any phone can pair", async () => {
  await page.goto("/settings/");
  await expect(page.getByRole("heading", { name: "Paired phones" })).toBeVisible();
  await expect(page.getByText("The relay isn't set up.")).toBeVisible();
  await expect(page.getByRole("button", { name: "Pair a phone" })).toHaveCount(0);
  const response = await page.request.post("/api/relay/pairing", {
    headers: { origin: `http://localhost:${RUNTIME_PORT}` },
    data: {},
  });
  expect(response.status()).toBe(503);
});

test("approvals ask a signed-out visitor to sign in", async ({ browser }) => {
  const stranger = await browser.newPage();
  await stranger.goto("/approvals/");
  await expect(stranger.getByText("Sign in to see pending approvals")).toBeVisible();
  const response = await stranger.request.get("/api/approvals");
  expect(response.status()).toBe(401);
  await stranger.close();
});

test("one passkey signature approves exactly the selected requests", async () => {
  seedApprovals();
  await page.goto("/approvals/");
  const reads = page.getByRole("region").filter({ hasText: "roadmap.md" });
  const highRisk = page.getByRole("region").filter({ hasText: "old-draft.md" });
  await expect(reads.getByText("3 requests")).toBeVisible();
  await expect(highRisk.getByText(/High risk, and it can't be undone/)).toBeVisible();
  // The R2 request is never on a card with others, so it has no checkbox.
  await expect(highRisk.getByRole("checkbox")).toHaveCount(0);

  await reads.getByText("All details").first().click();
  await expect(reads.getByText("Data written or sent").first()).toBeVisible();

  await reads.getByLabel(/budget\.md$/).uncheck();
  await reads.getByRole("button", { name: "Approve 2 with passkey" }).click();
  await expect(page.getByText("Approved 2 requests from research.")).toBeVisible();

  // Only the deselected read and the delete are left.
  const left = page.getByRole("region").filter({ hasText: "budget.md" });
  await expect(left.getByText("1 request", { exact: true })).toBeVisible();
  await expect(page.getByText("roadmap.md")).toHaveCount(0);
});

test("denying needs no passkey and records the reason", async () => {
  const card = page.getByRole("region").filter({ hasText: "budget.md" });
  await card.getByRole("button", { name: "Deny…" }).click();
  await card.getByLabel("Reason (optional)").fill("Not that file");
  await card.getByRole("button", { name: "Deny request" }).click();
  await expect(page.getByText(/^Denied test\.read on /)).toBeVisible();
  await expect(page.getByRole("region").filter({ hasText: "budget.md" })).toHaveCount(0);
});

test("a high-risk request is approved on its own", async () => {
  const card = page.getByRole("region").filter({ hasText: "old-draft.md" });
  await card.getByRole("button", { name: "Approve 1 with passkey" }).click();
  await expect(page.getByText("Approved 1 request from research.")).toBeVisible();
  await expect(page.getByText("Nothing is waiting for your decision.")).toBeVisible();

  await page.goto("/audit/");
  const table = page.getByRole("table");
  await expect(table.getByText("approval.approved", { exact: true })).toHaveCount(3);
  await expect(table.getByText("approval.denied", { exact: true })).toHaveCount(1);
  await page.getByRole("button", { name: "Verify chain" }).click();
  await expect(page.getByText("Chain intact")).toBeVisible();
});

test("the Stop button stops everything until a passkey resumes it", async () => {
  seedApprovals();
  await page.goto("/approvals/");
  await expect(page.getByText("roadmap.md").first()).toBeVisible();

  await page.getByRole("button", { name: "Stop", exact: true }).click();
  const banner = page.getByRole("region", { name: "Emergency stop is on" });
  await expect(banner).toBeVisible();
  await expect(banner.getByText(/from the dashboard\./)).toBeVisible();
  await expect(page.getByRole("button", { name: "Stop", exact: true })).toHaveCount(0);

  // Pending requests were cancelled, and the banner follows the owner to every page.
  await page.reload();
  await expect(page.getByText("Nothing is waiting for your decision.")).toBeVisible();
  await page.goto("/settings/");
  await expect(banner).toBeVisible();

  await banner.getByRole("button", { name: "Resume with passkey" }).click();
  await expect(banner).toHaveCount(0);
  await expect(page.getByRole("button", { name: "Stop", exact: true })).toBeVisible();
});

test("a stop from the command line shows up in the dashboard", async () => {
  execFileSync("uv", ["run", "--locked", "syrion", "stop", "--reason", "testing the stop"], {
    cwd: RUNTIME_DIR,
    env: { ...process.env, ...RUNTIME_ENV },
    encoding: "utf8",
  });
  await page.goto("/");
  const banner = page.getByRole("region", { name: "Emergency stop is on" });
  await expect(banner.getByText(/from the command line\./)).toBeVisible();
  await expect(banner.getByText("Reason: testing the stop")).toBeVisible();
  await banner.getByRole("button", { name: "Resume with passkey" }).click();
  await expect(banner).toHaveCount(0);

  await page.goto("/audit/");
  const table = page.getByRole("table");
  await expect(table.getByText("stop.engaged", { exact: true })).toHaveCount(2);
  await expect(table.getByText("stop.resumed", { exact: true })).toHaveCount(2);
  await page.getByRole("button", { name: "Verify chain" }).click();
  await expect(page.getByText("Chain intact")).toBeVisible();
});

test("Chat search stays off until a passkey turns it on, and goes off at once", async () => {
  await page.goto("/settings/");
  const card = page.getByRole("region", { name: "Chat search" });
  const chats = card.getByRole("switch", { name: "Past chats: off" });
  await expect(chats).toBeVisible();
  await expect(card.getByRole("switch", { name: "Vault notes: off" })).toBeVisible();
  await expect(card.getByText(/Searching by words only/)).toBeVisible();
  await chats.click();
  await expect(card.getByRole("switch", { name: "Past chats: on" })).toBeVisible();
  await expect(card.getByText(/Turns off on/)).toBeVisible();
  await card.getByRole("switch", { name: "Past chats: on" }).click();
  await expect(card.getByRole("switch", { name: "Past chats: off" })).toBeVisible();

  await page.goto("/audit/");
  const table = page.getByRole("table");
  await expect(table.getByText("chatsearch.enabled", { exact: true })).toHaveCount(1);
  await expect(table.getByText("chatsearch.disabled", { exact: true })).toHaveCount(1);
});

test("signing out ends the session", async () => {
  await page.goto("/settings/");
  await page.getByRole("button", { name: "Sign out" }).click();
  await expect(page.getByText("Sign in to see your passkeys")).toBeVisible();
  // The cookie is gone and the server-side session is ended: the API refuses.
  const response = await page.request.get("/api/auth/session");
  expect(response.status()).toBe(401);
});
