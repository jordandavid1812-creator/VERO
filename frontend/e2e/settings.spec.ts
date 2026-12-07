import { devices, expect, test, type Page } from "@playwright/test";
import { openSidebarIfMobile, resetOwnerState, signIn } from "./helpers";

async function openSettings(page: Page) {
  await openSidebarIfMobile(page);
  await page.getByRole("button", { name: "Settings" }).click();
  return page.getByRole("dialog", { name: "Settings" });
}

// Leave the shared server as we found it, even when a step fails, so a retry (and the
// tests after this one) start from the defaults.
test.afterEach(async ({ page }) => {
  await resetOwnerState(page).catch(() => undefined);
});

test("settings: your look persists, shortcuts remap, an owner lock reaches a member", async ({ page, browser }, info) => {
  await signIn(page, "owner");
  await resetOwnerState(page);
  await page.reload();
  await expect(page.getByLabel("Message", { exact: true })).toBeVisible();
  const html = page.locator("html");
  let settings = await openSettings(page);
  const look = settings.getByRole("group", { name: "Appearance" });

  // Your own choices, labelled as yours, applied at once and on the next load.
  await look.getByRole("radio", { name: "Ocean" }).click();
  await look.getByLabel("Text size", { exact: true }).selectOption("large");
  await expect(html).toHaveAttribute("data-accent", "ocean");
  await expect(html).toHaveAttribute("data-text", "large");
  await expect(settings.getByTestId("source-appearance.accent")).toContainText("Yours");

  // Remap "Show keyboard shortcuts" and use it.
  await settings.getByRole("button", { name: "Change shortcut: Show keyboard shortcuts" }).click();
  await expect(settings.getByTestId("combo-help")).toHaveText("Press keys…");
  await page.keyboard.press("Control+Shift+H");
  await expect(settings.getByTestId("combo-help")).toContainText("Shift+H");
  await settings.getByRole("button", { name: "Close settings" }).click();

  await page.reload();
  // Drawn from the saved cookie before any script runs.
  await expect(html).toHaveAttribute("data-accent", "ocean");
  await expect(html).toHaveAttribute("data-text", "large");
  await expect(page.getByLabel("Message", { exact: true })).toBeVisible();
  await expect(html).toHaveAttribute("data-settings", "ready"); // your keys have loaded
  await page.keyboard.press("Control+Shift+H");
  const help = page.getByRole("dialog", { name: "Keyboard shortcuts" });
  await expect(help).toBeVisible();
  await help.getByRole("button", { name: "Close shortcuts" }).click();

  // The owner sets an accent for everyone and locks it; it beats the owner's own choice too.
  settings = await openSettings(page);
  const everyone = settings.getByRole("list", { name: "Settings for everyone" });
  await everyone.getByLabel("Default for everyone: Accent colour").selectOption("dusk");
  const lock = everyone.getByLabel("Lock for everyone: Accent colour");
  await lock.click(); // saved on the server first, then shown
  await expect(lock).toBeChecked();
  await expect(html).toHaveAttribute("data-accent", "dusk");
  await expect(settings.getByTestId("source-appearance.accent")).toContainText("Locked by the owner");

  // A new member sees the locked accent and can't change it.
  await settings.getByRole("button", { name: "Create invite link" }).click();
  const link = (await settings.getByTestId("invite-link").textContent())!.trim();
  const device = info.project.name === "mobile" ? devices["Pixel 7"] : devices["Desktop Chrome"];
  const ctx = await browser.newContext({ ...device, baseURL: "http://localhost:3000" });
  const member = await ctx.newPage();
  await member.goto(link);
  await member.getByLabel("Username").fill(`m${Date.now().toString(36)}`);
  await member.getByLabel("Password").fill("member password long enough");
  await member.getByRole("button", { name: "Join" }).click();
  await expect(member.getByLabel("Message", { exact: true })).toBeVisible();
  await expect(member.locator("html")).toHaveAttribute("data-accent", "dusk");
  const theirs = await openSettings(member);
  await expect(theirs.getByTestId("source-appearance.accent")).toContainText("Locked by the owner");
  await expect(theirs.getByRole("radio", { name: "Ember" })).toBeDisabled();
  await expect(theirs.getByRole("list", { name: "Settings for everyone" })).toHaveCount(0);
  await ctx.close();

  // Put everything back (both browser projects share one server).
  await everyone.getByLabel("Default for everyone: Accent colour").selectOption("");
  await expect(html).toHaveAttribute("data-accent", "ocean");
  await look.getByRole("button", { name: "Reset Accent colour" }).click();
  await look.getByRole("button", { name: "Reset Text size" }).click();
  await settings.getByRole("button", { name: "Reset all shortcuts" }).click();
  await expect(html).toHaveAttribute("data-accent", "night");
  await expect(html).toHaveAttribute("data-text", "default");
  await expect(settings.getByTestId("combo-help")).not.toContainText("Shift+H");
});

test("share links: off until the owner allows them; a read-only copy anyone with the link can open", async ({
  page,
  browser,
}) => {
  await signIn(page, "owner");
  const stamp = Date.now().toString(36);
  await openSidebarIfMobile(page);
  await page.getByRole("button", { name: "New chat", exact: true }).click();
  await page.getByLabel("Model", { exact: true }).selectOption("fake:echo");
  await page.getByLabel("Message", { exact: true }).fill(`Plan a picnic ${stamp}`);
  await page.getByRole("button", { name: "Send" }).click();
  await expect(page.locator('article[data-role="assistant"]').last()).toHaveAttribute("data-status", "complete");
  // Off by default: no Share button.
  await expect(page.getByRole("button", { name: "Share chat" })).toHaveCount(0);

  let settings = await openSettings(page);
  const everyone = settings.getByRole("list", { name: "Settings for everyone" });
  await everyone.getByLabel("Default for everyone: Share links").selectOption("public");
  await settings.getByRole("button", { name: "Close settings" }).click();

  await page.getByRole("button", { name: "Share chat" }).click();
  const dialog = page.getByRole("dialog", { name: "Share chat" });
  await expect(dialog).toContainText("Tool steps, sources, memories and file contents are never included");
  await dialog.getByRole("button", { name: "Create link" }).click();
  const url = await dialog.getByLabel("Share link").inputValue();
  expect(url).toMatch(/^http:\/\/localhost:3000\/share\/[A-Za-z0-9_-]{40,}$/);

  // Someone who isn't signed in opens it.
  const ctx = await browser.newContext({ baseURL: "http://localhost:3000" });
  const visitor = await ctx.newPage();
  await visitor.goto(url);
  await expect(visitor.getByTestId("shared-title")).toBeVisible();
  await expect(visitor.getByRole("list", { name: "Shared messages" })).toContainText(`Plan a picnic ${stamp}`);
  await expect(visitor.locator('meta[name="robots"]')).toHaveAttribute("content", /noindex/);
  await expect(visitor.getByLabel("Message", { exact: true })).toHaveCount(0); // read-only

  // Stopping the link takes it away.
  await dialog.getByRole("button", { name: "Stop sharing this link" }).click();
  await visitor.reload();
  await expect(visitor.getByText("This link doesn't work")).toBeVisible();
  await ctx.close();

  // Sharing off again for the next run.
  settings = await openSettings(page);
  await settings
    .getByRole("list", { name: "Settings for everyone" })
    .getByLabel("Default for everyone: Share links")
    .selectOption("");
  await expect(settings.getByRole("list", { name: "Your share links" })).toHaveCount(0);
});
