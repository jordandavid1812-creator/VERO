import { expect, test, type Page } from "@playwright/test";
import { openSidebarIfMobile, signIn } from "./helpers";

async function propose(page: Page, content: string) {
  await page.getByLabel("Message", { exact: true }).fill(`tool: memory_propose {"content": "${content}"}`);
  await page.getByRole("button", { name: "Send" }).click();
  await expect(page.locator('article[data-role="assistant"]').last()).toHaveAttribute("data-status", "complete");
}

test("memory: suggestions need approval, edit, reject, manage in the panel", async ({ page }) => {
  await signIn(page, "owner");
  const stamp = Date.now().toString(36);
  await openSidebarIfMobile(page);
  await page.getByRole("button", { name: "New chat", exact: true }).click();
  await page.getByLabel("Model", { exact: true }).selectOption("fake:tools");

  // 1) Vero suggests; nothing is saved until the user decides. Edit, then save.
  await propose(page, `Likes jazz ${stamp}`);
  const card = page.getByTestId("memory-suggestion");
  await expect(card).toHaveCount(1);
  await expect(card).toContainText(`Likes jazz ${stamp}`);
  await expect(card.getByTestId("memory-flag")).toHaveCount(0);
  await card.getByRole("button", { name: "Edit" }).click();
  await card.getByLabel("Edit memory").fill(`Likes jazz and blues ${stamp}`);
  await card.getByRole("button", { name: "Save", exact: true }).click();
  await expect(card).toHaveCount(0);

  // 2) Another suggestion, turned down from the chat.
  await propose(page, `Plays chess ${stamp}`);
  await expect(card).toContainText(`Plays chess ${stamp}`);
  await card.getByRole("button", { name: "Don't save" }).click();
  await expect(card).toHaveCount(0);

  // 3) A third waits; the sidebar shows it needs review.
  await propose(page, `Has a cat named Miso ${stamp}`);
  await openSidebarIfMobile(page);
  await page.getByRole("button", { name: "Memory, 1 to review" }).click();
  const panel = page.getByRole("dialog", { name: "Memory" });
  const review = panel.getByRole("region", { name: "Waiting for your review" });
  await expect(review).toContainText(`Has a cat named Miso ${stamp}`);
  await review.getByRole("button", { name: "Save", exact: true }).click();
  await expect(review).toHaveCount(0);

  // 4) Saved list, adding by hand, secrets refused, delete.
  const saved = panel.getByRole("region", { name: "Saved memories" });
  await expect(saved).toContainText(`Likes jazz and blues ${stamp}`);
  await expect(saved).toContainText(`Has a cat named Miso ${stamp}`);
  await expect(saved).not.toContainText(`Plays chess ${stamp}`);
  await panel.getByLabel("New memory").fill(`my password is hunter2-${stamp}`);
  await panel.getByRole("button", { name: "Add", exact: true }).click();
  await expect(panel.getByRole("alert")).toContainText("doesn't keep secrets");
  await panel.getByLabel("New memory").fill(`Lives near the sea ${stamp}`);
  await panel.getByRole("button", { name: "Add", exact: true }).click();
  await expect(saved).toContainText(`Lives near the sea ${stamp}`);
  await saved.getByRole("button", { name: `Delete memory: Has a cat named Miso ${stamp}` }).click();
  await expect(saved).not.toContainText(`Has a cat named Miso ${stamp}`);

  // 5) The switch turns memory off and on.
  const toggle = panel.getByLabel("Use memory in my chats");
  await toggle.uncheck();
  await expect(panel).toContainText("Vero neither sees nor suggests memories");
  await toggle.check();
  await expect(toggle).toBeChecked();
  await panel.getByRole("button", { name: "Close memory" }).click();
});
