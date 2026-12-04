import { expect, test } from "@playwright/test";

const DESKTOP_MIN = 1024; // Tailwind's lg breakpoint

test("navigation reaches every page and marks the current one", async ({ page, viewport }) => {
  await page.goto("/");
  const nav = page.getByRole("navigation", { name: "Main" });
  await expect(nav).toHaveCount(1); // only one of sidebar / tab bar is visible

  const isDesktop = (viewport?.width ?? 0) >= DESKTOP_MIN;
  const box = await nav.boundingBox();
  if (isDesktop) expect(box?.x).toBe(0);
  else expect((box?.y ?? 0) + (box?.height ?? 0)).toBeCloseTo(viewport?.height ?? 0, 0);

  for (const [label, heading] of [
    ["Chat", "Chat"],
    ["Notes", "Notes"],
    ["Jobs", "Jobs"],
    ["Applications", "Applications"],
    ["Tasks", "Tasks"],
    ["Research", "Research"],
    ["Insights", "Insights"],
    ["Learning", "Learning"],
    ["Agents", "Agents"],
    ["Developer", "Developer"],
    ["Websites", "Websites"],
    ["Approvals", "Approvals"],
    ["Usage", "Usage"],
    ["Audit", "Audit log"],
    ["Settings", "Settings"],
    ["Home", "Home"],
  ] as const) {
    await nav.getByRole("link", { name: label }).click();
    await expect(page.getByRole("heading", { level: 1, name: heading })).toBeVisible();
    await expect(nav.getByRole("link", { name: label })).toHaveAttribute("aria-current", "page");
  }
});

test("theme toggle cycles and persists across reloads", async ({ page }) => {
  await page.goto("/");
  const html = page.locator("html");
  const toggle = page.getByRole("button", { name: /^Theme:/ });

  await expect(html).not.toHaveAttribute("data-theme");
  await toggle.click();
  await expect(html).toHaveAttribute("data-theme", "light");
  await toggle.click();
  await expect(html).toHaveAttribute("data-theme", "dark");

  await page.reload();
  await expect(html).toHaveAttribute("data-theme", "dark");

  await page.getByRole("button", { name: /^Theme:/ }).click();
  await expect(html).not.toHaveAttribute("data-theme");
});

test("skip link moves focus to the main content", async ({ page }) => {
  await page.goto("/agents/");
  await page.keyboard.press("Tab");
  const skip = page.getByRole("link", { name: "Skip to content" });
  await expect(skip).toBeFocused();
  await page.keyboard.press("Enter");
  await expect(page.locator("#main")).toBeFocused();
});

test("runtime status shows online when the runtime answers", async ({ page }) => {
  await page.route("**/api/health", (route) =>
    route.fulfill({ json: { status: "ok", version: "0.1.0", database: "ok" } }),
  );
  await page.goto("/");
  await expect(page.getByText("Runtime online")).toBeVisible();
  await expect(page.getByText("v0.1.0")).toBeVisible();
});

test("runtime status shows offline when the runtime is unreachable", async ({ page }) => {
  await page.route("**/api/health", (route) => route.abort("connectionrefused"));
  await page.goto("/");
  await expect(page.getByText("Runtime offline")).toBeVisible();
});

test("unknown pages show the not-found page", async ({ page }) => {
  const response = await page.goto("/does-not-exist/");
  expect(response?.status()).toBe(404);
  await expect(page.getByRole("heading", { level: 1, name: "Page not found" })).toBeVisible();
});
