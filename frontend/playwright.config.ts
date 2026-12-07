import { defineConfig, devices } from "@playwright/test";
import os from "node:os";
import path from "node:path";

// E2E runs the real FastAPI backend (with the offline fake provider) and the
// production Next.js server. Each run uses a fresh temporary data dir.
const dataDir = path.join(os.tmpdir(), `nova-e2e-${process.pid}`);
export const SETUP_CODE = "e2e-setup-code";

export default defineConfig({
  testDir: "./e2e",
  fullyParallel: false,
  workers: 1,
  retries: process.env.CI ? 1 : 0,
  reporter: [["list"]],
  use: {
    baseURL: "http://localhost:3000",
    trace: "retain-on-failure",
  },
  projects: [
    { name: "desktop", use: { ...devices["Desktop Chrome"] } },
    { name: "mobile", use: { ...devices["Pixel 7"] } },
  ],
  webServer: [
    {
      command: "uv run --directory ../backend nova",
      url: "http://127.0.0.1:8000/healthz",
      reuseExistingServer: false,
      timeout: 120_000,
      env: {
        NOVA_DATA_DIR: dataDir,
        NOVA_ENABLE_FAKE_PROVIDER: "true",
        NOVA_DEFAULT_MODEL: "fake:echo",
        NOVA_SETUP_TOKEN: SETUP_CODE,
        NOVA_PUBLIC_ORIGIN: "http://localhost:3000",
        NOVA_LOGIN_MAX_ATTEMPTS: "50",
      },
    },
    {
      command: "npx next start -p 3000",
      url: "http://localhost:3000",
      reuseExistingServer: false,
      timeout: 120_000,
      env: { NEXT_TELEMETRY_DISABLED: "1", NOVA_HSTS: "false" },
    },
  ],
});
