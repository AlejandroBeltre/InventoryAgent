import { defineConfig, devices } from "@playwright/test";

// The built app in a real browser, against the answers that each test gives for /api (e2e/).
const PORT = 4173;
const URL = `http://127.0.0.1:${String(PORT)}`;

export default defineConfig({
  testDir: "e2e",
  forbidOnly: process.env["CI"] !== undefined,
  reporter: "list",
  use: { baseURL: URL, locale: "en-US", timezoneId: "UTC", trace: "retain-on-failure", actionTimeout: 5000 },
  projects: [{ name: "chromium", use: { ...devices["Desktop Chrome"] } }],
  webServer: {
    command: `npx vite build && npx vite preview --host 127.0.0.1 --port ${String(PORT)} --strictPort`,
    url: URL,
    reuseExistingServer: false,
  },
});
