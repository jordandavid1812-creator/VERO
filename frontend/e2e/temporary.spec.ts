import { expect, test } from "@playwright/test";
import { openSidebarIfMobile, signIn } from "./helpers";

test("temporary chat: banner, not in history or search, normal chats unaffected", async ({ page }) => {
  await signIn(page, "owner");
  const stamp = Date.now().toString(36);
  await openSidebarIfMobile(page);
  await page.getByRole("button", { name: "New chat", exact: true }).click();
  await page.getByLabel("Model", { exact: true }).selectOption("fake:echo");

  const toggle = page.getByRole("button", { name: "Temporary chat" });
  await expect(toggle).toHaveAttribute("aria-pressed", "false");
  await toggle.click();
  await expect(toggle).toHaveAttribute("aria-pressed", "true");
  const banner = page.getByTestId("temporary-banner");
  await expect(banner).toContainText("won't use or suggest memories");

  await page.getByLabel("Message", { exact: true }).fill(`quokka ${stamp}`);
  await page.getByRole("button", { name: "Send" }).click();
  const reply = page.locator('article[data-role="assistant"]').last();
  await expect(reply).toHaveAttribute("data-status", "complete");
  await expect(reply).toContainText(`Echo: quokka ${stamp}`);
  // Once created, the banner says when it will be erased; the toggle is gone.
  await expect(banner).toContainText("erased on");
  await expect(toggle).toHaveCount(0);

  // Not found by search.
  await openSidebarIfMobile(page);
  await page.getByLabel("Search chats").fill(`quokka ${stamp}`);
  await expect(page.getByRole("list", { name: "Search results" })).toContainText("No matches");
  await page.getByLabel("Search chats").fill("");

  // A new chat starts as a normal chat again.
  await page.getByRole("button", { name: "New chat", exact: true }).click();
  await expect(page.getByRole("button", { name: "Temporary chat" })).toHaveAttribute("aria-pressed", "false");
  await expect(page.getByTestId("temporary-banner")).toHaveCount(0);
});
