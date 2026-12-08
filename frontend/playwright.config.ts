import { defineConfig, devices } from "@playwright/test";
import { spawnSync } from "node:child_process";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";

// E2E runs the real FastAPI backend (with the offline fake provider) and the
// production Next.js server. Each run uses a fresh temporary data dir.
const dataDir = path.join(os.tmpdir(), `vero-e2e-${process.pid}`);
export const SETUP_CODE = "e2e-setup-code";

// One MCP connection: the backend's small test server, run with the backend's Python.
const backend = path.resolve(__dirname, "../backend");
const python = path.join(backend, ".venv", process.platform === "win32" ? "Scripts/python.exe" : "bin/python");
const mcpConfig = path.join(dataDir, "mcp.json");
// Windows reuses process ids: start from an empty folder so an earlier run's data can't leak in.
fs.rmSync(dataDir, { recursive: true, force: true });
fs.mkdirSync(dataDir, { recursive: true });
fs.writeFileSync(
  mcpConfig,
  JSON.stringify({
    servers: {
      demo: {
        command: python,
        args: ["-I", path.join(backend, "tests", "mcp_demo_server.py")],
        tool_risk: { add: "safe" },
      },
    },
  }),
);

// A small Obsidian vault the owner may sync (read-only).
const vaultDir = path.join(dataDir, "vault");
fs.mkdirSync(path.join(vaultDir, "Projects"), { recursive: true });
fs.writeFileSync(path.join(vaultDir, "Inbox.md"), ["# Inbox", "Buy seeds.", ""].join("\n"));
fs.writeFileSync(path.join(vaultDir, "Projects", "Garden.md"), ["# Garden", "Plant tomatoes in May.", ""].join("\n"));

// The code runner is tested only where its image has been built (it is never pulled).
const runnerImage = spawnSync("docker", ["image", "inspect", "vero-python-runner:1"], { stdio: "ignore" }).status === 0;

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
      command: "uv run --directory ../backend python -m vero",
      url: "http://127.0.0.1:8000/healthz",
      reuseExistingServer: false,
      timeout: 120_000,
      env: {
        VERO_DATA_DIR: dataDir,
        VERO_ENABLE_FAKE_PROVIDER: "true",
        VERO_DEFAULT_MODEL: "fake:echo",
        VERO_SETUP_TOKEN: SETUP_CODE,
        VERO_PUBLIC_ORIGIN: "http://localhost:3000",
        VERO_LOGIN_MAX_ATTEMPTS: "50",
        // Set on the API only: the web app streams uploads, so no rebuild is needed.
        VERO_UPLOAD_MAX_BYTES: "40000000",
        VERO_MCP_CONFIG: mcpConfig,
        VERO_OBSIDIAN_VAULTS: `notes=${vaultDir}`,
        VERO_ENABLE_CODE_RUNNER: runnerImage ? "true" : "false",
        // A dummy bot: pairing codes work; nothing here calls Telegram.
        VERO_TELEGRAM_BOT_TOKEN: "123456789:e2e_dummy_token_not_real_000000000",
        VERO_TELEGRAM_WEBHOOK_SECRET: "e2e_webhook_secret_0123456789abcdef",
        VERO_TELEGRAM_BOT_USERNAME: "vero_e2e_bot",
      },
    },
    {
      command: "npx next start -p 3000",
      url: "http://localhost:3000",
      reuseExistingServer: false,
      timeout: 120_000,
      env: { NEXT_TELEMETRY_DISABLED: "1", VERO_HSTS: "false" },
    },
  ],
});
