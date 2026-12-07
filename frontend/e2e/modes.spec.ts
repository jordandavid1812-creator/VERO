import { expect, test } from "@playwright/test";
import { openSidebarIfMobile, signIn } from "./helpers";

test("thinking modes: picked per chat, reasoning summary folded under the reply", async ({ page }) => {
  await signIn(page, "owner");
  const stamp = Date.now().toString(36);
  await openSidebarIfMobile(page);
  await page.getByRole("button", { name: "New chat", exact: true }).click();
  await page.getByLabel("Model", { exact: true }).selectOption("fake:echo");

  const mode = page.getByLabel("Thinking mode", { exact: true });
  await expect(mode).toHaveValue("think"); // the default
  await page.getByLabel("Message", { exact: true }).fill(`plan ${stamp}`);
  await page.getByRole("button", { name: "Send" }).click();
  let reply = page.locator('article[data-role="assistant"]').last();
  await expect(reply).toHaveAttribute("data-status", "complete");

  // Think asks for a reasoning summary; it is folded away until opened.
  const summary = reply.getByText("Reasoning summary");
  await expect(summary).toBeVisible();
  await expect(reply.getByText(`Considered: plan ${stamp}`)).toBeHidden();
  await summary.click();
  await expect(reply.getByText(`Considered: plan ${stamp}`)).toBeVisible();

  // Switching this chat to Quick: no extended thinking, so no summary; the reply says Quick.
  await mode.selectOption("quick");
  await page.getByLabel("Message", { exact: true }).fill(`fast ${stamp}`);
  await page.getByRole("button", { name: "Send" }).click();
  reply = page.locator('article[data-role="assistant"]').last();
  await expect(reply).toHaveAttribute("data-status", "complete");
  await expect(reply).toContainText(`Echo: fast ${stamp}`);
  await expect(reply.getByText("Reasoning summary")).toHaveCount(0);
  await expect(reply).toContainText("· Quick");

  // The chat keeps its mode when opened again; a new chat starts on the default.
  await page.reload();
  await expect(page.getByLabel("Message", { exact: true })).toBeVisible();
  await openSidebarIfMobile(page);
  await page.getByRole("button", { name: "New chat", exact: true }).click();
  await expect(page.getByLabel("Thinking mode", { exact: true })).toHaveValue("think");
  await openSidebarIfMobile(page);
  await page.getByRole("button", { name: new RegExp(`^plan ${stamp}`, "i") }).first().click();
  await expect(page.getByLabel("Thinking mode", { exact: true })).toHaveValue("quick");
});
