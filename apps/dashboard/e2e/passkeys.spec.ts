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

test("signing out ends the session", async () => {
  await page.getByRole("button", { name: "Sign out" }).click();
  await expect(page.getByText("Sign in to see your passkeys")).toBeVisible();
  // The cookie is gone and the server-side session is ended: the API refuses.
  const response = await page.request.get("/api/auth/session");
  expect(response.status()).toBe(401);
});
