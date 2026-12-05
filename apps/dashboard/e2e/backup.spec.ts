/**
 * Settings -> Backups (ADR-0052): read-only status, setup steps before a folder is chosen, and the
 * warnings when the daily backup fails or is out of date.
 */
import AxeBuilder from "@axe-core/playwright";
import { expect, test, type Page } from "@playwright/test";

import type { BackupStatus } from "../src/lib/runtime";

const NOW = Math.floor(Date.now() / 1000);

const WORKING: BackupStatus = {
  folder: "H:\\Syrion-backups",
  folder_ok: true,
  keep: 14,
  every_hours: 24,
  count: 3,
  total_bytes: 12 * 1024 * 1024,
  newest: {
    name: "syrion-backup-20261205-090000.zip",
    bytes: 4 * 1024 * 1024,
    created_at: NOW - 3600,
    manual: false,
  },
  stale: false,
  last_error: null,
  last_error_at: null,
};

async function signedIn(page: Page, status: BackupStatus) {
  await page.route("**/api/auth/session", (route) =>
    route.fulfill({
      json: {
        created_at: NOW,
        expires_at: NOW + 3600,
        idle_expires_at: NOW + 900,
        passkey_id: "0".repeat(32),
        passkey_label: "Test PC",
      },
    }),
  );
  await page.route("**/api/approvals", (route) => route.fulfill({ json: [] }));
  await page.route("**/api/backup", (route) => route.fulfill({ json: status }));
}

const card = (page: Page) => page.getByRole("region", { name: "Backups" });

test("a working backup shows its folder and the newest copy", async ({ page }) => {
  await signedIn(page, WORKING);
  await page.goto("/settings/");
  await expect(card(page).getByText("Working")).toBeVisible();
  await expect(card(page).getByText("H:\\Syrion-backups")).toBeVisible();
  await expect(card(page).getByText("4.0 MB")).toBeVisible();
  await expect(card(page).getByText(/3 in the folder \(12\.0 MB\)/)).toBeVisible();
  await expect(card(page).getByRole("alert")).toHaveCount(0);
  // Read-only: nothing on the card changes the backups.
  await expect(card(page).getByRole("button")).toHaveCount(0);

  const results = await new AxeBuilder({ page })
    .include('section[aria-labelledby="backup-heading"]')
    .withTags(["wcag2a", "wcag2aa", "wcag21a", "wcag21aa", "wcag22aa"])
    .analyze();
  expect(results.violations).toEqual([]);
});

test("before a folder is chosen, the card says how", async ({ page }) => {
  await signedIn(page, { ...WORKING, folder: null, folder_ok: false, count: 0, newest: null });
  await page.goto("/settings/");
  await expect(card(page).getByText("Not set up")).toBeVisible();
  await expect(card(page).getByText("uv run syrion backup set H:\\Syrion-backups")).toBeVisible();
});

test("a failed daily backup and an old one are flagged", async ({ page }) => {
  await signedIn(page, {
    ...WORKING,
    folder_ok: false,
    stale: true,
    last_error: "no_folder",
    last_error_at: NOW - 600,
  });
  await page.goto("/settings/");
  await expect(card(page).getByText("Failing")).toBeVisible();
  await expect(card(page).getByRole("alert")).toContainText("is the drive plugged in?");

  await page.unroute("**/api/backup");
  await page.route("**/api/backup", (route) =>
    route.fulfill({ json: { ...WORKING, stale: true } }),
  );
  await page.reload();
  await expect(card(page).getByText("Out of date")).toBeVisible();
  await expect(card(page).getByRole("alert")).toContainText("No backup in the last 3 days");
  const results = await new AxeBuilder({ page })
    .include('section[aria-labelledby="backup-heading"]')
    .withTags(["wcag2a", "wcag2aa", "wcag21a", "wcag21aa", "wcag22aa"])
    .analyze();
  expect(results.violations).toEqual([]);
});
