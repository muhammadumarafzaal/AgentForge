import { defineConfig, devices } from "@playwright/test";

/** Needs the API, worker and web app running. See docs/TESTING_GUIDE.md. */
export default defineConfig({
  testDir: "e2e",
  timeout: 45_000,
  expect: { timeout: 10_000 },
  workers: 1,
  reporter: "list",
  use: {
    baseURL: process.env.E2E_BASE_URL ?? "http://localhost:3000",
    trace: "retain-on-failure",
    ...devices["Desktop Chrome"],
    // Set E2E_BROWSER=chrome to use an installed Chrome instead of downloading a browser.
    channel: process.env.E2E_BROWSER,
  },
});
