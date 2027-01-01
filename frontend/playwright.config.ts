import { defineConfig } from "@playwright/test";

import { PAGE } from "./e2e/addresses";
import { isLive } from "./src/config";

/** End-to-end tests: the built page in a real browser, with the fake backend (e2e/). */
export default defineConfig({
  testDir: "e2e",
  // Two builds, two sets of tests: `npm run e2e` runs both (D-036).
  ...(isLive() ? { testIgnore: "recorded.spec.ts" } : { testMatch: "recorded.spec.ts" }),
  outputDir: "test-results",
  workers: 1, // the built page knows one backend address, so one test at a time
  retries: 0, // a test that fails only sometimes must be seen
  forbidOnly: true,
  timeout: 15_000,
  reporter: "list",
  use: {
    baseURL: PAGE,
    // Second lock besides the guard in fixtures.ts: the browser finds no other computer.
    launchOptions: { args: ["--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE localhost"] },
  },
  webServer: { command: "node e2e/static-server.ts", url: PAGE, reuseExistingServer: false },
});
