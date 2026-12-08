import { expect, test } from "@playwright/test";
import { openSidebarIfMobile, signIn } from "./helpers";

test("private chat: local model only, clear banner, no research or voice", async ({ page }) => {
  await signIn(page, "owner");
  const stamp = Date.now().toString(36);
  await openSidebarIfMobile(page);
  await page.getByRole("button", { name: "New chat", exact: true }).click();
  await page.getByLabel("Model", { exact: true }).selectOption("fake:echo");

  const toggle = page.getByRole("button", { name: "Private chat" });
  await expect(toggle).toHaveAttribute("aria-pressed", "false");
  await expect(page.getByRole("button", { name: "Research" })).toBeVisible();
  await expect(page.getByRole("button", { name: "Talk to Vero" })).toBeVisible();
  await toggle.click();
  await expect(toggle).toHaveAttribute("aria-pressed", "true");

  // The banner says what private means, and the model picker offers only the local model.
  const banner = page.getByTestId("private-banner");
  await expect(banner).toContainText("answered only by llama3 (ollama)");
  await expect(banner).toContainText("No cloud model");
  const picker = page.getByLabel("Model", { exact: true });
  await expect(picker).toHaveValue("ollama:llama3");
  await expect(picker.locator("option")).toHaveCount(1);
  // Research and the microphone are not offered.
  await expect(page.getByRole("button", { name: "Research" })).toHaveCount(0);
  await expect(page.getByRole("button", { name: "Talk to Vero" })).toHaveCount(0);
  await expect(page.getByRole("button", { name: "Hands-free" })).toHaveCount(0);

  await page.getByLabel("Message", { exact: true }).fill(`otter ${stamp}`);
  await page.getByRole("button", { name: "Send" }).click();
  const reply = page.locator('article[data-role="assistant"]').last();
  await expect(reply).toHaveAttribute("data-status", "complete");
  await expect(reply).toContainText(`Local reply: otter ${stamp}`);
  await expect(banner).toBeVisible();
  await expect(toggle).toHaveCount(0);
  // Marked in the chat list too.
  await expect(page.getByRole("list", { name: "Chat list" })).toContainText("Private:");

  // A new chat is a normal one again, with the full model list.
  await openSidebarIfMobile(page);
  await page.getByRole("button", { name: "New chat", exact: true }).first().click();
  await expect(page.getByRole("button", { name: "Private chat" })).toHaveAttribute("aria-pressed", "false");
  await expect(page.getByTestId("private-banner")).toHaveCount(0);
  expect(await page.getByLabel("Model", { exact: true }).locator("option").count()).toBeGreaterThan(1);
});
