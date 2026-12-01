import AxeBuilder from "@axe-core/playwright";
import { expect, test, type Page } from "@playwright/test";

import type { SystemStatus } from "../src/lib/runtime";

const GIB = 1024 ** 3;
const NOW = Math.floor(Date.now() / 1000);

const SESSION = {
  created_at: NOW,
  expires_at: NOW + 3600,
  idle_expires_at: NOW + 900,
  passkey_id: "0".repeat(32),
  passkey_label: "Test PC",
};

const READINGS: SystemStatus = {
  taken_at: NOW,
  cpu: { available: true, reason: null, percent: 33.4, cores: 16 },
  memory: { available: true, reason: null, total_bytes: 48 * GIB, available_bytes: 16 * GIB },
  disk: { available: true, reason: null, total_bytes: 1000 * GIB, free_bytes: 500 * GIB },
  gpu: {
    available: true,
    reason: null,
    driver: "610.88",
    devices: [
      {
        index: 0,
        name: "NVIDIA GeForce RTX 2070 SUPER",
        memory_total_bytes: 8 * GIB,
        memory_used_bytes: 2 * GIB,
        memory_free_bytes: 6 * GIB,
        utilization_percent: 4,
        temperature_c: 47,
      },
    ],
  },
  ollama: {
    reachable: true,
    version: "0.40.16",
    detail: null,
    loaded: [{ name: "gemma3:4b", vram_bytes: 3 * GIB }],
  },
  models: [
    {
      name: "qwen3:4b-instruct-2507-q4_K_M",
      role: "instruct",
      provider: "ollama",
      cloud: false,
      free_tier_trains: false,
      default: true,
      installed: true,
      loaded: false,
      fits: true,
      reason: "fits",
      switched_off: false,
    },
    {
      name: "qwen3:8b",
      role: "reasoning",
      provider: "ollama",
      cloud: false,
      free_tier_trains: false,
      default: false,
      installed: false,
      loaded: false,
      fits: false,
      reason:
        "needs about 5.70 GiB of VRAM (5.20 GiB plus 0.50 GiB margin) but only 4.50 GiB is free",
      switched_off: false,
    },
    {
      name: "gemma3:4b",
      role: "vision",
      provider: "ollama",
      cloud: false,
      free_tier_trains: false,
      default: false,
      installed: true,
      loaded: true,
      fits: true,
      reason: "already loaded",
      switched_off: false,
    },
    {
      name: "openai/gpt-oss-120b",
      role: "Cloud (Groq): strong and fast",
      provider: "groq",
      cloud: true,
      free_tier_trains: false,
      default: false,
      installed: true,
      loaded: false,
      fits: true,
      reason: "does not run on this PC",
      switched_off: false,
    },
    {
      name: "gemini-3.8-flash",
      role: "Cloud (Gemini): harder questions",
      provider: "gemini",
      cloud: true,
      free_tier_trains: false,
      default: false,
      installed: false,
      loaded: false,
      fits: true,
      reason: "does not run on this PC",
      switched_off: false,
    },
  ],
};

const UNREADABLE: SystemStatus = {
  ...READINGS,
  memory: { available: false, reason: "the reading failed (RuntimeError)" },
  gpu: { available: false, reason: "no NVIDIA GPU was found", devices: [] },
  ollama: { reachable: false, version: null, detail: "Ollama is not running", loaded: null },
  models: READINGS.models.map((m) => ({
    ...m,
    loaded: false,
    fits: false,
    reason: "GPU memory cannot be checked: no NVIDIA GPU was found",
    switched_off: false,
  })),
};

async function signedInWith(page: Page, status: SystemStatus) {
  await page.route("**/api/auth/session", (route) => route.fulfill({ json: SESSION }));
  await page.route("**/api/approvals", (route) => route.fulfill({ json: [] }));
  await page.route("**/api/system/status", (route) => route.fulfill({ json: status }));
}

function panel(page: Page) {
  return page.getByRole("status").filter({ hasText: "Models" });
}

test("the system panel asks a signed-out visitor to sign in", async ({ page }) => {
  await page.route("**/api/auth/session", (route) =>
    route.fulfill({ status: 401, json: { error: "unauthenticated" } }),
  );
  await page.goto("/");
  await expect(page.getByText("to see this PC's readings.")).toBeVisible();
});

test("the system panel shows the readings and which models fit", async ({ page }) => {
  await signedInWith(page, READINGS);
  await page.goto("/");
  const system = panel(page);
  await expect(system.getByText("33% in use, 16 logical cores")).toBeVisible();
  await expect(system.getByText("16.0 GiB free of 48.0 GiB")).toBeVisible();
  await expect(system.getByText("NVIDIA GeForce RTX 2070 SUPER")).toBeVisible();
  await expect(system.getByText("VRAM 6.0 GiB free of 8.0 GiB, load 4%, 47 °C")).toBeVisible();
  await expect(system.getByText("gemma3:4b (3.0 GiB)")).toBeVisible();
  await expect(system.getByText("Fits now")).toBeVisible();
  await expect(system.getByText("Loaded", { exact: true })).toBeVisible();
  await expect(system.getByText("Doesn't fit now")).toBeVisible();
  await expect(system.getByText(/only 4\.50 GiB is free/)).toBeVisible();
  await expect(system.getByText("Unavailable")).toHaveCount(0);
  // Cloud models show their API key state, never a fit: they use nothing on this PC.
  await expect(system.getByText("Cloud · Groq")).toBeVisible();
  await expect(system.getByText("API key set")).toBeVisible();
  await expect(system.getByText("Cloud · Gemini")).toBeVisible();
  await expect(system.getByText("No API key")).toBeVisible();
  await expect(system.getByText("does not run on this PC")).toHaveCount(0);

  const results = await new AxeBuilder({ page })
    .withTags(["wcag2a", "wcag2aa", "wcag21a", "wcag21aa", "wcag22aa"])
    .analyze();
  expect(results.violations).toEqual([]);
});

test("readings that can't be taken show as unavailable, never as numbers", async ({ page }) => {
  await signedInWith(page, UNREADABLE);
  await page.goto("/");
  const system = panel(page);
  await expect(system.getByText("no NVIDIA GPU was found", { exact: true })).toBeVisible();
  await expect(system.getByText("the reading failed (RuntimeError)")).toBeVisible();
  await expect(system.getByText("Unavailable")).toHaveCount(2);
  await expect(system.getByText("Not reachable")).toBeVisible();
  await expect(system.getByText("Ollama is not running")).toBeVisible();
  await expect(system.getByText("GiB free of 48.0 GiB")).toHaveCount(0);
  await expect(system.getByText("Doesn't fit now")).toHaveCount(3);
});

test("the system panel says unavailable when the runtime can't be reached", async ({ page }) => {
  await page.route("**/api/auth/session", (route) => route.fulfill({ json: SESSION }));
  await page.route("**/api/approvals", (route) => route.fulfill({ json: [] }));
  await page.route("**/api/system/status", (route) => route.abort("connectionrefused"));
  await page.goto("/");
  await expect(page.getByText("Can't reach the runtime. Is it running?")).toBeVisible();
});
