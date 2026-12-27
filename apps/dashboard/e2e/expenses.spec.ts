import AxeBuilder from "@axe-core/playwright";
import { expect, test, type Page } from "@playwright/test";

import type { ExpenseSettings, Expenses } from "../src/lib/runtime";

const NOW = Math.floor(Date.now() / 1000);

const SESSION = {
  created_at: NOW,
  expires_at: NOW + 3600,
  idle_expires_at: NOW + 900,
  passkey_id: "0".repeat(32),
  passkey_label: "Test PC",
};

const SETTINGS: ExpenseSettings = {
  period: "month",
  week_start: 0,
  schedule: "biweekly",
  payday: "2026-12-18",
  pay_days: [15, 31],
  budgets: { day: null, week: null, payday: null, month: 150000 },
};

function report(fields: Partial<Expenses> = {}): Expenses {
  return {
    settings: SETTINGS,
    period: "month",
    offset: 0,
    start: "2026-12-01",
    end: "2026-12-31",
    today: "2026-12-27",
    total: 171230,
    count: 3,
    budget: 150000,
    left: -21230,
    previous_total: 98000,
    categories: [
      { category: "groceries", total: 120000, count: 2 },
      { category: "uncategorised", total: 51230, count: 1 },
    ],
    days: [
      { date: "2026-12-03", total: 51230 },
      { date: "2026-12-20", total: 120000 },
    ],
    receipts: [
      {
        id: "a".repeat(32),
        date: "2026-12-20",
        merchant: "No Frills",
        category: "groceries",
        total: 120000,
      },
      { id: "b".repeat(32), date: "2026-12-03", merchant: "", category: null, total: 51230 },
    ],
    unchecked: 1,
    other_currency: 2,
    undated: 0,
    ...fields,
  };
}

async function signedIn(page: Page, answer: (url: URL) => Expenses) {
  const asked: URL[] = [];
  await page.route("**/api/auth/session", (route) => route.fulfill({ json: SESSION }));
  await page.route("**/api/approvals", (route) => route.fulfill({ json: [] }));
  await page.route("**/api/expenses?*", (route) => {
    const url = new URL(route.request().url());
    asked.push(url);
    return route.fulfill({ json: answer(url) });
  });
  return asked;
}

test("the month's total, budget, categories and what was left out", async ({ page }) => {
  await signedIn(page, () => report());
  await page.goto("/expenses/");
  await expect(page.getByRole("heading", { name: "$1,712.30" })).toBeVisible();
  if (process.env.EXPENSES_SHOT)
    await page.screenshot({ path: process.env.EXPENSES_SHOT, fullPage: true });
  await expect(page.getByText("3 confirmed receipts.")).toBeVisible();
  await expect(page.getByText("$732.30 more than the period before ($980.00).")).toBeVisible();
  await expect(page.getByText("Over by $212.30").first()).toBeVisible();
  await expect(page.getByText("December 2026")).toBeVisible();
  await expect(page.getByText("isn't confirmed yet")).toBeVisible();
  await expect(page.getByText("2 receipts are in another currency")).toBeVisible();
  await expect(page.getByText("No category").first()).toBeVisible();
  await expect(page.getByText("Unknown shop")).toBeVisible();
  const csv = page.getByRole("link", { name: "Download CSV" });
  await expect(csv).toHaveAttribute("href", /\/api\/expenses\/export\?offset=0&period=month$/);
  await expect(page.getByRole("button", { name: "The period after" })).toBeEnabled();

  const scan = await new AxeBuilder({ page }).analyze();
  expect(scan.violations).toEqual([]);
});

test("choosing a period and stepping back asks for that one", async ({ page }) => {
  const asked = await signedIn(page, (url) =>
    report({
      period: (url.searchParams.get("period") as Expenses["period"] | null) ?? "month",
      offset: Number(url.searchParams.get("offset")),
      start: "2026-12-14",
      end: "2026-12-20",
    }),
  );
  await page.goto("/expenses/");
  await page.getByRole("button", { name: "Week" }).click();
  await expect(page.getByRole("button", { name: "Week" })).toHaveAttribute("aria-pressed", "true");
  await page.getByRole("button", { name: "The period before" }).click();
  await expect(page.getByText("Last week")).toBeVisible();
  const last = asked.at(-1);
  expect(last?.searchParams.get("period")).toBe("week");
  expect(last?.searchParams.get("offset")).toBe("-1");
  await page.getByRole("button", { name: "Now" }).click();
  await expect(page.getByText("This week")).toBeVisible();
});

test("settings save in cents and a bad budget is caught first", async ({ page }) => {
  await signedIn(page, () => report());
  let saved: unknown = null;
  await page.route("**/api/expenses/settings", (route) => {
    saved = route.request().postDataJSON();
    return route.fulfill({ json: saved });
  });
  await page.goto("/expenses/");
  await page.getByLabel("Week").last().fill("abc");
  await page.getByRole("button", { name: "Save settings" }).click();
  await expect(page.getByRole("main").getByRole("alert")).toContainText(
    "The week budget isn't an amount",
  );
  expect(saved).toBeNull();

  await page.getByLabel("Week").last().fill("400");
  await page.getByLabel("A week starts on").selectOption("6");
  await page.getByLabel("You get paid").selectOption("semimonthly");
  await page.getByLabel("Second payday").fill("30");
  await page.getByRole("button", { name: "Save settings" }).click();
  await expect(page.getByRole("status").filter({ hasText: "Saved." })).toBeVisible();
  expect(saved).toEqual({
    period: "month",
    week_start: 6,
    schedule: "semimonthly",
    payday: "2026-12-18",
    pay_days: [15, 30],
    budgets: { day: null, week: 40000, payday: null, month: 150000 },
  });
});

test("a runtime without Expenses says to update it", async ({ page }) => {
  await page.route("**/api/auth/session", (route) => route.fulfill({ json: SESSION }));
  await page.route("**/api/approvals", (route) => route.fulfill({ json: [] }));
  await page.route("**/api/expenses?*", (route) =>
    route.fulfill({ status: 404, json: { error: "not_found" } }),
  );
  await page.goto("/expenses/");
  await expect(page.getByRole("main").getByRole("alert")).toHaveText(
    "This PC's Syrion is older than the dashboard. Restart Syrion, then try again.",
  );
  await expect(page.getByText("Loading…")).toHaveCount(0);
});
