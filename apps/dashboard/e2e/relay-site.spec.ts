/** The PC's warning when the relay's site doesn't match the deployed release (ADR-0027, T-03). */
import AxeBuilder from "@axe-core/playwright";
import { expect, test, type Page } from "@playwright/test";

import type { RelaySite } from "../src/lib/runtime";

const NOW = Math.floor(Date.now() / 1000);

const SESSION = {
  created_at: NOW,
  expires_at: NOW + 3600,
  idle_expires_at: NOW + 900,
  passkey_id: "0".repeat(32),
  passkey_label: "Test PC",
};

const SITE: RelaySite = {
  state: "ok",
  verified: true,
  checked_at: NOW,
  commit: "c".repeat(40),
  detail: null,
  files: [],
};

async function openHome(page: Page, site: RelaySite) {
  await page.route("**/api/auth/session", (route) => route.fulfill({ json: SESSION }));
  await page.route("**/api/approvals", (route) => route.fulfill({ json: [] }));
  await page.route("**/api/system/status", (route) => route.abort("connectionrefused"));
  await page.route("**/api/relay/site", (route) => route.fulfill({ json: site }));
  await page.goto("/");
  await expect(page.getByRole("heading", { name: "Runtime" })).toBeVisible();
}

test("nothing shows while the site matches or the relay isn't set up", async ({ page }) => {
  await openHome(page, SITE);
  await expect(page.getByText("Phones can't approve")).toHaveCount(0);
  await page.unrouteAll();
  await openHome(page, { ...SITE, state: null, verified: false, checked_at: null, commit: null });
  await expect(page.getByText("Phones can't approve")).toHaveCount(0);
});

test("a changed file on the site is shown on the PC", async ({ page }) => {
  await openHome(page, {
    ...SITE,
    state: "mismatch",
    verified: false,
    detail: "1 file differ",
    files: ["_next/static/chunks/app.js"],
  });
  await expect(
    page.getByRole("heading", { name: "The relay site doesn't match the release you deployed" }),
  ).toBeVisible();
  await expect(page.getByText("_next/static/chunks/app.js")).toBeVisible();
  const results = await new AxeBuilder({ page })
    .withTags(["wcag2a", "wcag2aa", "wcag21a", "wcag21aa", "wcag22aa"])
    .analyze();
  expect(results.violations).toEqual([]);
});

test("a site that couldn't be checked is shown on the PC", async ({ page }) => {
  await openHome(page, { ...SITE, state: "unavailable", verified: false, detail: "site: timeout" });
  await expect(
    page.getByRole("heading", { name: "The relay site couldn't be checked" }),
  ).toBeVisible();
  await expect(page.getByText("Detail: site: timeout")).toBeVisible();
});
