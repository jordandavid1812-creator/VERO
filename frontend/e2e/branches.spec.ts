import { expect, test } from "@playwright/test";
import { openSidebarIfMobile, signIn } from "./helpers";

test("edit, versions, retry, branch into a new chat, summarise", async ({ page }) => {
  await signIn(page, "owner");
  const stamp = Date.now().toString(36);
  await openSidebarIfMobile(page);
  await page.getByRole("button", { name: "New chat", exact: true }).click();
  await page.getByLabel("Model", { exact: true }).selectOption("fake:echo");

  const message = page.getByLabel("Message", { exact: true });
  const last = () => page.locator('article[data-role="assistant"]').last();
  async function say(text: string) {
    await message.fill(text);
    await page.getByRole("button", { name: "Send" }).click();
    await expect(last()).toHaveAttribute("data-status", "complete");
    await expect(last().getByRole("button", { name: "Retry" })).toBeVisible();
  }
  await say(`My cat ${stamp} is grey`);
  await say("What colour is it?");

  // 1) Edit the second message: a new version replaces it on screen.
  const second = page.locator('article[data-role="user"]').nth(1);
  await second.getByRole("button", { name: "Edit" }).click();
  await page.getByLabel("Edited message").fill("Is it fluffy?");
  await page.getByRole("button", { name: "Save and send" }).click();
  await expect(last()).toContainText("Echo: Is it fluffy? (history=2)");
  const edited = page.locator('article[data-role="user"]').nth(1);
  await expect(edited).toContainText("Is it fluffy?");
  await expect(edited.getByTestId("version")).toHaveText("2/2");
  // Back to the first version: its reply comes back too.
  await edited.getByRole("button", { name: "Previous version" }).click();
  await expect(page.locator('article[data-role="user"]').nth(1)).toContainText("What colour is it?");
  await expect(last()).toContainText("Echo: What colour is it?");
  await expect(page.locator('article[data-role="user"]').nth(1).getByTestId("version")).toHaveText("1/2");

  // 2) Retry the last reply: a second version of the reply.
  await last().getByRole("button", { name: "Retry" }).click();
  await expect(last().getByTestId("version")).toHaveText("2/2");
  await expect(last()).toHaveAttribute("data-status", "complete");
  await expect(page.locator("article")).toHaveCount(4);

  // 3) Summarise: the divider appears, and the summary can be read.
  await page.getByRole("button", { name: "Summarise earlier messages" }).click();
  const divider = page.getByTestId("summary-divider");
  await expect(divider).toBeVisible();
  await divider.locator("summary").click();
  await expect(divider).toContainText(`Summary: My cat ${stamp} is grey`);
  await say("And now?");
  await expect(last()).toContainText("[summary]");

  // 4) Branch from the first reply into a new chat.
  await page.locator('article[data-role="assistant"]').first().getByRole("button", { name: "Branch" }).click();
  await expect(page.getByTestId("forked-banner")).toContainText("Branched from");
  await expect(page.getByTestId("chat-title")).toContainText("(branch)");
  await expect(page.locator("article")).toHaveCount(2);
  // The branch keeps the summary of the messages it copied.
  await expect(page.getByTestId("summary-divider")).toBeVisible();
  await say("Different direction");
  await expect(last()).toContainText("Echo: Different direction (history=0) [summary]");
  // The banner links back to the original chat.
  await page.getByTestId("forked-banner").getByRole("button").click();
  await expect(page.locator("article")).toHaveCount(6);
});
