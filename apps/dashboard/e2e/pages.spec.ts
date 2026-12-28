import AxeBuilder from "@axe-core/playwright";
import { expect, test, type Page } from "@playwright/test";

const PAGES = [
  { path: "/", heading: "Home" },
  { path: "/chat/", heading: "Chat" },
  { path: "/notes/", heading: "Notes" },
  { path: "/mail/", heading: "Mail" },
  { path: "/receipts/", heading: "Receipts" },
  { path: "/expenses/", heading: "Expenses" },
  { path: "/calendar/", heading: "Calendar" },
  { path: "/jobs/", heading: "Jobs" },
  { path: "/applications/", heading: "Applications" },
  { path: "/tasks/", heading: "Tasks" },
  { path: "/research/", heading: "Research" },
  { path: "/insights/", heading: "Insights" },
  { path: "/learning/", heading: "Learning" },
  { path: "/agents/", heading: "Agents" },
  { path: "/developer/", heading: "Developer" },
  { path: "/websites/", heading: "Websites" },
  { path: "/macros/", heading: "Macro settings" },
  { path: "/approvals/", heading: "Approvals" },
  { path: "/usage/", heading: "Usage" },
  { path: "/audit/", heading: "Audit log" },
  { path: "/settings/", heading: "Settings" },
  { path: "/login/", heading: "Sign in" },
  { path: "/enroll/", heading: "Add a passkey" },
] as const;

const SCHEMES = ["light", "dark"] as const;

async function expectNoHorizontalOverflow(page: Page) {
  const overflow = await page.evaluate(
    () => document.documentElement.scrollWidth - document.documentElement.clientWidth,
  );
  expect(overflow, "page should not scroll sideways").toBeLessThanOrEqual(0);
}

for (const { path, heading } of PAGES) {
  for (const colorScheme of SCHEMES) {
    test(`${path} renders accessibly in ${colorScheme} mode`, async ({ page }) => {
      await page.emulateMedia({ colorScheme });
      await page.goto(path);
      await expect(page.getByRole("heading", { level: 1, name: heading })).toBeVisible();
      // Wait for the runtime check to settle so axe sees the final state.
      if (path === "/") await expect(page.getByText("Runtime offline")).toBeVisible();
      await expectNoHorizontalOverflow(page);

      const results = await new AxeBuilder({ page })
        .withTags(["wcag2a", "wcag2aa", "wcag21a", "wcag21aa", "wcag22aa"])
        .analyze();
      expect(results.violations).toEqual([]);
    });
  }
}
