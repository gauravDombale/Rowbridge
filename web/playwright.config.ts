import { defineConfig, devices } from "@playwright/test";

export default defineConfig({
  testDir: "e2e",
  forbidOnly: Boolean(process.env.CI),
  use: { baseURL: "http://localhost:3000", trace: "retain-on-failure" },
  projects: [{ name: "chromium", use: { ...devices["Desktop Chrome"] } }],
  // Reuses `make dev` when it is already running, and otherwise starts it without a real model,
  // whatever .env says
  webServer: {
    command: "make -C .. dev",
    env: { LLM_MODE: "fake" },
    url: "http://localhost:3000/api/v1/readyz",
    reuseExistingServer: true,
    timeout: 120_000,
    gracefulShutdown: { signal: "SIGINT", timeout: 20_000 },
  },
});
