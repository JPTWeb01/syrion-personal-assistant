/** The Websites page on the PC (ADR-0039), against a mocked runtime. */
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

function check(state: string, ago: number, extra: Record<string, unknown> = {}) {
  return {
    checked_at: NOW - ago,
    state,
    status: state === "down" ? null : 200,
    ms: state === "down" ? null : 180,
    cert_days: state === "down" ? null : 60,
    detail: null,
    ...extra,
  };
}

const UP = {
  id: "a".repeat(32),
  url: "https://example.com",
  enabled: true,
  every: 3600,
  added_at: NOW - 86400,
  last: check("up", 60),
  history: [check("up", 7200), check("down", 3660, { detail: "timeout" }), check("up", 60)],
};

const SOON = {
  id: "b".repeat(32),
  url: "https://example.org",
  enabled: true,
  every: 900,
  added_at: NOW - 86400,
  last: check("soon", 120, { cert_days: 12 }),
  history: [check("soon", 120, { cert_days: 12 })],
};

const NEW = {
  id: "c".repeat(32),
  url: "https://example.net",
  enabled: false,
  every: 3600,
  added_at: NOW,
  last: null,
  history: [],
};

async function signedIn(page: Page) {
  const calls: string[] = [];
  let fresh: Record<string, unknown> = { ...NEW };
  await page.route("**/api/auth/session", (route) => route.fulfill({ json: SESSION }));
  await page.route("**/api/approvals", (route) => route.fulfill({ json: [] }));
  await page.route("**/api/websites", (route) =>
    route.fulfill({ json: { sites: [UP, SOON, NEW] } }),
  );
  await page.route(/\/api\/websites\/[0-9a-f]{32}(\/\w+)?$/, async (route) => {
    const path = new URL(route.request().url()).pathname;
    const body = route.request().postDataJSON() as Record<string, unknown>;
    calls.push(`${path.split("/").slice(3).join("/")} ${JSON.stringify(body)}`);
    if (path.endsWith("/remove")) return route.fulfill({ status: 204 });
    if (path.endsWith("/check")) {
      if (path.includes("b".repeat(32)))
        return route.fulfill({ status: 429, json: { error: "too_soon" } });
      return route.fulfill({
        json: {
          ...UP,
          last: check("down", 0, { detail: "http_503" }),
          history: [...UP.history, check("down", 0, { detail: "http_503" })],
        },
      });
    }
    fresh = { ...fresh, ...body };
    return route.fulfill({ json: fresh });
  });
  return calls;
}

test("lists the sites with their last check and history", async ({ page }) => {
  await signedIn(page);
  await page.goto("/websites/");
  await expect(page.getByRole("heading", { level: 1, name: "Websites" })).toBeVisible();
  await expect(page.getByRole("status")).toHaveText("2 ticked sites, none down.");
  const up = page.getByRole("listitem").filter({ hasText: "example.com" });
  await expect(up.getByText("Up", { exact: true })).toBeVisible();
  await expect(up.getByText(/Loaded in 180 ms\. Padlock: 60 days left\./)).toBeVisible();
  await expect(up.getByRole("img", { name: "Last 3 checks: 1 down" })).toBeVisible();
  const soon = page.getByRole("listitem").filter({ hasText: "example.org" });
  await expect(soon.getByText("Padlock soon")).toBeVisible();
  await expect(soon.getByLabel("How often to check example.org")).toHaveValue("900");
  const fresh = page.getByRole("listitem").filter({ hasText: "example.net" });
  await expect(fresh.getByText("Not checked yet")).toBeVisible();
  await expect(fresh.getByText("Unticked: not checked on the timer.")).toBeVisible();
  await expect(fresh.getByLabel("How often to check example.net")).toBeDisabled();
  const results = await new AxeBuilder({ page })
    .withTags(["wcag2a", "wcag2aa", "wcag21a", "wcag21aa", "wcag22aa"])
    .analyze();
  expect(results.violations).toEqual([]);
});

test("tick, the timer, Check now and remove act at once", async ({ page }) => {
  const calls = await signedIn(page);
  await page.goto("/websites/");
  const fresh = page.getByRole("listitem").filter({ hasText: "example.net" });
  await fresh.getByRole("checkbox").check();
  await expect(fresh.getByRole("checkbox")).toBeChecked();
  await fresh.getByLabel("How often to check example.net").selectOption("86400");
  await expect(fresh.getByLabel("How often to check example.net")).toHaveValue("86400");

  const up = page.getByRole("listitem").filter({ hasText: "example.com" });
  await up.getByRole("button", { name: "Check now" }).click();
  await expect(up.getByText("Down: the home page answered with error 503.")).toBeVisible();
  await expect(page.getByRole("status")).toHaveText("3 ticked sites, 1 down.");

  const soon = page.getByRole("listitem").filter({ hasText: "example.org" });
  await soon.getByRole("button", { name: "Check now" }).click();
  await expect(
    page
      .getByRole("alert")
      .filter({ hasText: "That site was checked less than a minute ago. Wait a moment." }),
  ).toBeVisible();

  await page.getByRole("button", { name: "Remove example.net" }).click();
  await expect(page.getByRole("listitem").filter({ hasText: "example.net" })).toHaveCount(0);
  expect(calls).toEqual([
    `${"c".repeat(32)} {"enabled":true}`,
    `${"c".repeat(32)} {"every":86400}`,
    `${"a".repeat(32)}/check {}`,
    `${"b".repeat(32)}/check {}`,
    `${"c".repeat(32)}/remove {}`,
  ]);
});

test("an address the runtime refuses says why, before any passkey prompt", async ({ page }) => {
  await signedIn(page);
  await page.route("**/api/websites/add/options", (route) =>
    route.fulfill({ status: 400, json: { error: "not_https" } }),
  );
  // Passkeys work only at localhost; 127.0.0.1 shows why the button is off.
  await page.goto("/websites/");
  await expect(page.getByRole("button", { name: "Add with passkey" })).toBeDisabled();
  await expect(page.getByText(/Passkeys only work at http:\/\/localhost/)).toBeVisible();
  await page.goto(page.url().replace("127.0.0.1", "localhost"));
  await page.getByLabel("Address").fill("http://example.com");
  await page.getByRole("button", { name: "Add with passkey" }).click();
  await expect(
    page.getByRole("alert").filter({ hasText: "Only https:// addresses are checked." }),
  ).toBeVisible();
});

test("signed out, the page asks to sign in", async ({ page }) => {
  await page.route("**/api/auth/session", (route) =>
    route.fulfill({ status: 401, json: { error: "not_signed_in" } }),
  );
  await page.goto("/websites/");
  await expect(page.getByText(/Sign in to see your websites/)).toBeVisible();
});
