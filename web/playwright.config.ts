import { defineConfig, devices } from "@playwright/test";

/**
 * End-to-end tests run against the web app and a LOCAL backend.
 *
 * - `E2E_BASE_URL` (default http://localhost:3000): the web app; started here
 *   with `npm run dev` unless `E2E_NO_SERVER=1`.
 * - `E2E_BACKEND=1` turns on the specs that need the backend.
 * - `E2E_MAIL_LOG`: comma-separated log files of the API and the worker running
 *   with `USE_CONSOLE_DELIVERY=true`; the specs read emailed codes from them.
 */
const baseURL = process.env.E2E_BASE_URL ?? "http://localhost:3000";

export default defineConfig({
  testDir: "./tests/e2e",
  fullyParallel: false,
  retries: process.env.CI ? 1 : 0,
  reporter: process.env.CI ? [["github"], ["html", { open: "never" }]] : "list",
  use: { baseURL, trace: "retain-on-failure" },
  projects: [{ name: "chromium", use: { ...devices["Desktop Chrome"] } }],
  webServer: process.env.E2E_NO_SERVER
    ? undefined
    : { command: "npm run dev", url: baseURL, reuseExistingServer: true, timeout: 120_000 },
});
