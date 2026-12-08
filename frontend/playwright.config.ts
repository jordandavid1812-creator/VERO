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

// The fake microphone plays this on a loop: 1 s quiet, 1.6 s of a voice-like sound (a
// harmonic tone at syllable rate), 1.4 s quiet. Enough for speech detection to start and end.
const micFile = path.join(dataDir, "fake-mic.wav");
{
  const rate = 16_000;
  const n = rate * 4;
  const buf = Buffer.alloc(44 + n * 2);
  buf.write("RIFF", 0);
  buf.writeUInt32LE(36 + n * 2, 4);
  buf.write("WAVEfmt ", 8);
  buf.writeUInt32LE(16, 16);
  buf.writeUInt16LE(1, 20);
  buf.writeUInt16LE(1, 22);
  buf.writeUInt32LE(rate, 24);
  buf.writeUInt32LE(rate * 2, 28);
  buf.writeUInt16LE(2, 32);
  buf.writeUInt16LE(16, 34);
  buf.write("data", 36);
  buf.writeUInt32LE(n * 2, 40);
  for (let i = 0; i < n; i++) {
    const t = i / rate;
    const voiced = t >= 1 && t < 2.6;
    const env = voiced ? 0.55 + 0.45 * Math.sin(2 * Math.PI * 4 * t) : 0;
    const v = [150, 300, 450, 600, 900].reduce((acc, f, k) => acc + Math.sin(2 * Math.PI * f * t + k) / (k + 1), 0);
    buf.writeInt16LE(Math.round(Math.max(-1, Math.min(1, env * v * 0.35)) * 32767), 44 + i * 2);
  }
  fs.writeFileSync(micFile, buf);
}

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
    // A fake microphone (no prompt) and sound allowed without a click, for the voice tests.
    launchOptions: {
      args: [
        "--use-fake-ui-for-media-stream",
        "--use-fake-device-for-media-stream",
        `--use-file-for-fake-audio-capture=${micFile}`,
        "--autoplay-policy=no-user-gesture-required",
      ],
    },
  },
  projects: [
    { name: "desktop", use: { ...devices["Desktop Chrome"] } },
    { name: "mobile", use: { ...devices["Pixel 7"] } },
  ],
  webServer: [
    {
      // A stand-in local model server (127.0.0.1 only) for Private chats.
      command: `"${python}" -I "${path.join(backend, "tests", "local_model_server.py")}" 11439`,
      url: "http://127.0.0.1:11439/v1/models",
      reuseExistingServer: false,
      timeout: 60_000,
    },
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
        VERO_OPENAI_COMPAT: JSON.stringify([
          { name: "ollama", base_url: "http://127.0.0.1:11439/v1", models: ["llama3"], local: true },
        ]),
        VERO_VOICE_STT: "fake",
        VERO_VOICE_TTS: "fake",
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
