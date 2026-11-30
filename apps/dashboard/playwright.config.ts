import { mkdtempSync } from "node:fs";
import { tmpdir } from "node:os";
import path from "node:path";

import { defineConfig, devices } from "@playwright/test";

const PORT = 4173;
/** The passkey tests run against the real runtime serving this build, on its own port. */
export const RUNTIME_PORT = 8799;

// The four widths from the brief: phone, tablet, laptop, desktop.
const VIEWPORTS = [
  { name: "phone-360", width: 360, height: 780 },
  { name: "tablet-768", width: 768, height: 1024 },
  { name: "laptop-1280", width: 1280, height: 800 },
  { name: "desktop-1920", width: 1920, height: 1080 },
] as const;

// A fresh, empty database for every run. Set once here; workers inherit it.
process.env.SYRION_E2E_DATA_DIR ??= mkdtempSync(path.join(tmpdir(), "syrion-e2e-"));
export const RUNTIME_DIR = path.resolve(__dirname, "../../services/runtime");
export const RUNTIME_ENV = {
  SYRION_PORT: String(RUNTIME_PORT),
  SYRION_DATA_DIR: process.env.SYRION_E2E_DATA_DIR,
  SYRION_DASHBOARD_DIR: path.resolve(__dirname, "out"),
  SYRION_LOG_LEVEL: "WARNING",
};

export default defineConfig({
  testDir: "./e2e",
  fullyParallel: true,
  forbidOnly: Boolean(process.env.CI),
  retries: process.env.CI ? 1 : 0,
  reporter: process.env.CI ? [["github"], ["html", { open: "never" }]] : "list",
  use: {
    baseURL: `http://127.0.0.1:${PORT}`,
    trace: "retain-on-failure",
  },
  projects: [
    ...VIEWPORTS.map(({ name, width, height }) => ({
      name,
      testIgnore: [/passkeys\.spec\.ts/, /remote\.spec\.ts/, /\.unit\.spec\.ts/],
      use: { ...devices["Desktop Chrome"], viewport: { width, height } },
    })),
    // Plain Node, no browser: the relay crypto against the runtime's shared vectors.
    { name: "unit", testMatch: /\.unit\.spec\.ts/ },
    // The relay's origin at phone size, with the relay and the PC faked in the test (ADR-0026).
    {
      name: "remote",
      testMatch: /remote\.spec\.ts/,
      use: { ...devices["Desktop Chrome"], viewport: { width: 360, height: 780 } },
    },
    {
      name: "passkeys",
      testMatch: /passkeys\.spec\.ts/,
      fullyParallel: false,
      // Passkeys are bound to the `localhost` RP ID, so these pages must be opened at localhost.
      use: { ...devices["Desktop Chrome"], baseURL: `http://localhost:${RUNTIME_PORT}` },
    },
  ],
  webServer: [
    // Tests run against the static export, exactly what gets deployed.
    {
      command: `npx --no-install serve out -l ${PORT} --no-port-switching`,
      url: `http://127.0.0.1:${PORT}`,
      reuseExistingServer: !process.env.CI,
    },
    {
      command: "uv run --locked syrion-runtime",
      cwd: RUNTIME_DIR,
      env: RUNTIME_ENV,
      url: `http://127.0.0.1:${RUNTIME_PORT}/api/health`,
      // Never reuse: the tests need the empty database created above.
      reuseExistingServer: false,
      timeout: 120_000,
    },
  ],
});
