import { expect, type Page } from "@playwright/test";
import { createHmac } from "node:crypto";
import { SETUP_CODE } from "../playwright.config";

export const PASSWORD = "e2e correct horse battery";

// One owner account per run; projects run sequentially (workers: 1), so the
// first test to arrive creates it and later ones sign in.
export async function signIn(page: Page, username: string) {
  await page.goto("/");
  const setup = page.getByRole("form", { name: "setup" });
  const login = page.getByRole("form", { name: "login" });
  await expect(setup.or(login)).toBeVisible();
  if (await setup.isVisible()) {
    await page.getByLabel("Username").fill(username);
    await page.getByLabel("Password").fill(PASSWORD);
    await page.getByLabel("Setup code").fill(SETUP_CODE);
    await page.getByRole("button", { name: "Create account" }).click();
  } else {
    await page.getByLabel("Username").fill(username);
    await page.getByLabel("Password").fill(PASSWORD);
    await page.getByRole("button", { name: "Sign in" }).click();
  }
  await expect(page.getByLabel("Message", { exact: true })).toBeVisible();
}

/**
 * Put the signed-in owner's settings and permission rules back to the defaults.
 * Both browser projects (and a retry) share one server, so a test that stops halfway
 * must not leave its changes for the next one. Safe to call when nothing changed.
 */
export async function resetOwnerState(page: Page) {
  await page.evaluate(async () => {
    const token = () => document.cookie.match(/(?:^|;\s*)vero_csrf=([^;]+)/)?.[1] ?? "";
    if (!token()) await fetch("/api/auth/csrf", { credentials: "same-origin" });
    const send = (method: string, url: string) =>
      fetch(url, { method, credentials: "same-origin", headers: { "x-csrf-token": decodeURIComponent(token()) } });
    for (const key of ["appearance.accent", "appearance.text_size", "appearance.motion", "shortcuts.keys"]) {
      await send("DELETE", `/api/settings/workspace/${key}`);
      await send("DELETE", `/api/settings/${key}`);
    }
    const tools = await fetch("/api/tools", { credentials: "same-origin" });
    if (tools.ok) {
      const { rules } = (await tools.json()) as { rules: { id: string }[] };
      for (const r of rules) await send("DELETE", `/api/tools/rules/${r.id}`);
    }
  });
}

export async function openSidebarIfMobile(page: Page) {
  const toggle = page.getByRole("button", { name: "Open chats" });
  const drawer = page.getByRole("complementary", { name: "Chats" });
  if ((await toggle.isVisible()) && (await drawer.getAttribute("data-open")) !== "true") {
    await toggle.click();
  }
}


/** RFC 6238 TOTP (SHA-1, 6 digits, 30 s) for a base32 secret, at a given step. */
export function totpAt(secretB32: string, step: number): string {
  const alphabet = "ABCDEFGHIJKLMNOPQRSTUVWXYZ234567";
  let bits = "";
  for (const ch of secretB32.replace(/=+$/, "").toUpperCase()) {
    bits += alphabet.indexOf(ch).toString(2).padStart(5, "0");
  }
  const bytes = Buffer.from(bits.match(/.{8}/g)!.map((b) => parseInt(b, 2)));
  const counter = Buffer.alloc(8);
  counter.writeBigUInt64BE(BigInt(step));
  const mac = createHmac("sha1", bytes).update(counter).digest();
  const off = mac[mac.length - 1] & 0x0f;
  const value = mac.readUInt32BE(off) & 0x7fffffff;
  return String(value % 1_000_000).padStart(6, "0");
}

export const currentStep = () => Math.floor(Date.now() / 1000 / 30);
