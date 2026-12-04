import AxeBuilder from "@axe-core/playwright";
import { expect, test, type Page } from "@playwright/test";

import type { CloudUsage, ModelUsage, UsageTotals } from "../src/lib/runtime";

const NOW = Math.floor(Date.now() / 1000);

const SESSION = {
  created_at: NOW,
  expires_at: NOW + 3600,
  idle_expires_at: NOW + 900,
  passkey_id: "0".repeat(32),
  passkey_label: "Test PC",
};

const ZERO: UsageTotals = {
  requests: 0,
  tokens: 0,
  failed: 0,
  rate_limited: 0,
  paid_equivalent_micro_usd: 0,
  charged_micro_usd: 0,
};

function model(
  provider: string,
  name: string,
  requests: number,
  tokens: number | null,
  extra: Partial<ModelUsage> = {},
): ModelUsage {
  return {
    provider,
    model: name,
    role: `Cloud (${provider})`,
    limits: {
      daily_requests: Math.floor((requests * 9) / 10),
      daily_tokens: tokens == null ? null : Math.floor((tokens * 9) / 10),
      spend_cap_micro_usd: 0,
      changed: false,
      free_requests_per_day: requests,
      free_tokens_per_day: tokens,
      checked: "2026-11-30, the provider's page",
    },
    last_24h: ZERO,
    this_month: ZERO,
    requests_left: Math.floor((requests * 9) / 10),
    tokens_left: tokens == null ? null : Math.floor((tokens * 9) / 10),
    next_free_at: null,
    ...extra,
  };
}

const EMPTY: CloudUsage = {
  tier: "free",
  taken_at: NOW,
  month_start: NOW - 86_400 * 10,
  models: [
    model("groq", "openai/gpt-oss-120b", 1000, 200_000),
    model("groq", "openai/gpt-oss-20b", 1000, 200_000),
    model("gemini", "gemini-3.5-flash-lite", 500, null),
    model("gemini", "gemini-3.8-flash", 20, null),
  ],
};

const USED: CloudUsage = {
  ...EMPTY,
  models: [
    model("groq", "openai/gpt-oss-120b", 1000, 200_000, {
      last_24h: { ...ZERO, requests: 3, tokens: 4_200, failed: 1, rate_limited: 1 },
      this_month: {
        ...ZERO,
        requests: 41,
        tokens: 61_500,
        failed: 2,
        rate_limited: 1,
        paid_equivalent_micro_usd: 12_345,
      },
      requests_left: 897,
      tokens_left: 175_800,
      next_free_at: NOW + 3600,
    }),
    model("groq", "openai/gpt-oss-20b", 1000, 200_000),
    model("gemini", "gemini-3.5-flash-lite", 500, null),
    model("gemini", "gemini-3.8-flash", 20, null, {
      last_24h: { ...ZERO, requests: 18, tokens: 9_000 },
      this_month: { ...ZERO, requests: 18, tokens: 9_000 },
      requests_left: 0,
      next_free_at: NOW + 7200,
    }),
  ],
};

async function signedInWith(page: Page, usage: CloudUsage) {
  await page.route("**/api/auth/session", (route) => route.fulfill({ json: SESSION }));
  await page.route("**/api/approvals", (route) => route.fulfill({ json: [] }));
  await page.route("**/api/usage/cloud", (route) => route.fulfill({ json: usage }));
}

function card(page: Page, name: string) {
  return page
    .getByRole("listitem")
    .filter({ has: page.getByRole("heading", { level: 3, name, exact: true }) });
}

test("usage asks a signed-out visitor to sign in", async ({ page }) => {
  await page.route("**/api/auth/session", (route) =>
    route.fulfill({ status: 401, json: { error: "unauthenticated" } }),
  );
  await page.goto("/usage/");
  await expect(page.getByText("Sign in to see cloud usage")).toBeVisible();
});

test("with nothing sent yet every model says None yet", async ({ page }) => {
  await signedInWith(page, EMPTY);
  await page.goto("/usage/");
  await expect(page.getByRole("heading", { level: 2, name: "Groq" })).toBeVisible();
  await expect(page.getByRole("heading", { level: 2, name: "Gemini" })).toBeVisible();
  await expect(page.getByText("None yet.")).toHaveCount(4);
  await expect(page.getByRole("table")).toHaveCount(0);
  await expect(card(page, "gemini-3.8-flash").getByText("18 of 18 requests left")).toBeVisible();
  await expect(
    card(page, "openai/gpt-oss-120b").getByText(
      "900 of 900 requests left, 180,000 of 180,000 tokens",
    ),
  ).toBeVisible();
});

test("real counts per model, with what is left and when it frees up", async ({ page }) => {
  await signedInWith(page, USED);
  await page.goto("/usage/");
  const groq = card(page, "openai/gpt-oss-120b");
  const row = (name: string) => groq.getByRole("row", { name: new RegExp(`^${name}`) });
  await expect(row("Requests").getByRole("cell")).toHaveText(["3", "41"]);
  await expect(row("Tokens").getByRole("cell")).toHaveText(["4,200", "61,500"]);
  await expect(row("Paid-equivalent cost").getByRole("cell")).toHaveText(["$0", "$0.012345"]);
  await expect(row("Charged").getByRole("cell")).toHaveText(["$0", "$0"]);
  await expect(groq.getByText("897 of 900 requests left, 175,800 of 180,000 tokens")).toBeVisible();
  await expect(groq.getByText(/The oldest request stops counting/)).toBeVisible();

  const flash = card(page, "gemini-3.8-flash");
  await expect(flash.getByText("Limit reached")).toBeVisible();
  await expect(flash.getByText("0 of 18 requests left")).toBeVisible();
  await expect(flash.getByText(/Free tier allows 20 requests a day/)).toBeVisible();
  await expect(page.getByText("None yet.")).toHaveCount(2);

  for (const colorScheme of ["light", "dark"] as const) {
    // Set before loading, as pages.spec does: switching on a loaded page catches colours
    // mid-transition.
    await page.emulateMedia({ colorScheme });
    await page.reload();
    await expect(flash.getByText("Limit reached")).toBeVisible();
    const results = await new AxeBuilder({ page })
      .withTags(["wcag2a", "wcag2aa", "wcag21a", "wcag21aa", "wcag22aa"])
      .analyze();
    expect(results.violations).toEqual([]);
  }
  const overflow = await page.evaluate(
    () => document.documentElement.scrollWidth - document.documentElement.clientWidth,
  );
  expect(overflow).toBeLessThanOrEqual(0);
});

test("usage says unavailable when the runtime can't be reached", async ({ page }) => {
  await page.route("**/api/auth/session", (route) => route.fulfill({ json: SESSION }));
  await page.route("**/api/approvals", (route) => route.fulfill({ json: [] }));
  await page.route("**/api/usage/cloud", (route) => route.abort("connectionrefused"));
  await page.goto("/usage/");
  await expect(page.getByText("Can't reach the runtime. Is it running?")).toBeVisible();
});

test("the phone's tab labels never overlap or leave the screen", async ({ page, viewport }) => {
  test.skip((viewport?.width ?? 0) >= 1024, "the sidebar is used on wide screens");
  await page.goto("/usage/");
  const links = page.getByRole("navigation", { name: "Main" }).getByRole("link");
  await expect(links).toHaveCount(16);
  // The labels use the system font, so widths differ by OS. A label too long for its cell is cut
  // short with an ellipsis (the link's name stays whole), so measure what is shown: the text,
  // clipped to its label box. Labels must stay apart and on screen.
  const labels = await links.evaluateAll((els) =>
    els.map((el) => {
      const label = el.querySelector("span") ?? el;
      const range = document.createRange();
      range.selectNodeContents(label);
      const text = range.getBoundingClientRect();
      const box = label.getBoundingClientRect();
      return {
        text: el.textContent ?? "",
        top: Math.round(box.top),
        left: Math.max(text.left, box.left),
        right: Math.min(text.right, box.right),
      };
    }),
  );
  expect(new Set(labels.map((l) => l.top)).size, "two rows of tabs").toBe(2);
  const width = viewport?.width ?? 0;
  for (const [i, label] of labels.entries()) {
    expect(label.left, `${label.text} starts on screen`).toBeGreaterThanOrEqual(0);
    expect(label.right, `${label.text} ends on screen`).toBeLessThanOrEqual(width);
    const next = labels[i + 1];
    if (next && next.top === label.top)
      expect(
        next.left - label.right,
        `${label.text} and ${next.text} apart`,
      ).toBeGreaterThanOrEqual(2);
  }
});
