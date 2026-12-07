import { devices, expect, test, type Page } from "@playwright/test";
import { readFile } from "node:fs/promises";
import { currentStep, openSidebarIfMobile, signIn, totpAt } from "./helpers";

const USER_PASSWORD = "invited user long password";

async function openSettings(page: Page) {
  await openSidebarIfMobile(page);
  await page.getByRole("button", { name: "Settings" }).click();
  return page.getByRole("dialog", { name: "Settings" });
}

test("invite → join → 2FA sign-in → export → delete account", async ({ page, browser }, info) => {
  const cspErrors: string[] = [];
  const stamp = Date.now().toString(36);
  const username = `u${stamp}`;

  // Owner creates a one-time invite link.
  await signIn(page, "owner");
  let settings = await openSettings(page);
  await settings.getByRole("button", { name: "Create invite link" }).click();
  const link = (await settings.getByTestId("invite-link").textContent())!.trim();
  expect(link).toMatch(/\/#invite=[A-Za-z0-9_-]+$/);
  await expect(settings.getByRole("list", { name: "Invites" })).toContainText("user · pending");

  // The invited person opens it in their own browser.
  const device = info.project.name === "mobile" ? devices["Pixel 7"] : devices["Desktop Chrome"];
  const ctx = await browser.newContext({ ...device, baseURL: "http://localhost:3000" });
  const guest = await ctx.newPage();
  guest.on("console", (m) => {
    if (m.type() === "error" && /content security policy/i.test(m.text())) cspErrors.push(m.text());
  });
  await guest.goto(link);
  await expect(guest.getByRole("form", { name: "register" })).toBeVisible();
  await guest.getByLabel("Username").fill(username);
  await guest.getByLabel("Password").fill(USER_PASSWORD);
  await guest.getByRole("button", { name: "Join" }).click();
  await expect(guest.getByLabel("Message", { exact: true })).toBeVisible();
  expect(new URL(guest.url()).hash).toBe(""); // invite code removed from the address bar

  // Turn on two-factor.
  settings = await openSettings(guest);
  await settings.getByLabel("Password for two-factor").fill(USER_PASSWORD);
  await settings.getByRole("button", { name: "Set up two-factor" }).click();
  await expect(settings.getByRole("img", { name: "Two-factor QR code" })).toBeVisible();
  const secret = (await settings.getByTestId("totp-secret").textContent())!.trim();
  const step = currentStep();
  await settings.getByLabel("Authenticator code").fill(totpAt(secret, step));
  await settings.getByRole("button", { name: "Turn on" }).click();
  const codeItems = settings.getByRole("list", { name: "Recovery codes" }).getByRole("listitem");
  await expect(codeItems).toHaveCount(10);
  const recoveryCode = (await codeItems.first().textContent())!.trim();
  await settings.getByRole("button", { name: "I saved them" }).click();
  await expect(settings).toContainText("On · 10 recovery codes left");
  await settings.getByRole("button", { name: "Close settings" }).click();

  // Sign out; signing in now needs a code. A wrong one is refused.
  await openSidebarIfMobile(guest);
  await guest.getByRole("button", { name: "Sign out" }).click();
  await guest.getByLabel("Username").fill(username);
  await guest.getByLabel("Password").fill(USER_PASSWORD);
  await guest.getByRole("button", { name: "Sign in" }).click();
  await expect(guest.getByRole("form", { name: "two-factor" })).toBeVisible();
  await guest.getByLabel("Authentication code").fill("000000");
  await guest.getByRole("button", { name: "Verify" }).click();
  await expect(guest.getByRole("alert").filter({ hasText: /\S/ })).toHaveText("Invalid code");
  // The enrolment code cannot be replayed; the next step's code works.
  await guest.getByLabel("Authentication code").fill(totpAt(secret, step + 1));
  await guest.getByRole("button", { name: "Verify" }).click();
  await expect(guest.getByLabel("Message", { exact: true })).toBeVisible();

  // Some data, then export it.
  await guest.getByLabel("Message", { exact: true }).fill(`export me ${stamp}`);
  await guest.keyboard.press("Enter");
  await expect(guest.locator('article[data-role="assistant"]').last()).toHaveAttribute("data-status", "complete");
  settings = await openSettings(guest);
  const [download] = await Promise.all([
    guest.waitForEvent("download"),
    settings.getByRole("button", { name: "Export my data" }).click(),
  ]);
  expect(download.suggestedFilename()).toMatch(/^vero-export-.*\.json$/);
  const exported = await readFile((await download.path())!, "utf8");
  const data = JSON.parse(exported);
  expect(data.user.username).toBe(username);
  expect(exported).toContain(`export me ${stamp}`);
  expect(exported).not.toContain("password_hash");
  expect(exported).not.toContain(secret);

  // Delete the account (password + a recovery code + typed confirmation). A TOTP code
  // would need the clock to move on: the step+1 code was just used, and only one step
  // of drift is accepted.
  await settings.getByRole("button", { name: "Delete my account…" }).click();
  const del = settings.getByRole("form", { name: "Delete account" });
  await del.getByLabel("Password to delete").fill(USER_PASSWORD);
  await del.getByLabel("Code to delete").fill(recoveryCode);
  await expect(del.getByRole("button", { name: "Delete forever" })).toBeDisabled();
  await del.getByLabel("Type DELETE to confirm").fill("DELETE");
  await del.getByRole("button", { name: "Delete forever" }).click();
  await expect(guest.getByRole("form", { name: "login" })).toBeVisible();

  // The account is gone: it cannot sign in, and the owner no longer lists it.
  await guest.getByLabel("Username").fill(username);
  await guest.getByLabel("Password").fill(USER_PASSWORD);
  await guest.getByRole("button", { name: "Sign in" }).click();
  await expect(guest.getByRole("alert").filter({ hasText: /\S/ })).toHaveText("Invalid username or password");
  await ctx.close();

  await page.getByRole("button", { name: "Close settings" }).click();
  settings = await openSettings(page);
  await expect(settings.getByRole("list", { name: "Users" })).toBeVisible();
  await expect(settings.getByRole("list", { name: "Users" })).not.toContainText(username);
  await expect(settings.getByRole("list", { name: "Invites" })).toContainText("user · used");

  expect(cspErrors).toEqual([]);
});
