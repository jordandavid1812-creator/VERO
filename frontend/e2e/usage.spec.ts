import { expect, test } from "@playwright/test";
import { openSidebarIfMobile, signIn } from "./helpers";

test("usage: Auto mode routes a message, the dashboard counts it", async ({ page }) => {
  await signIn(page, "owner");
  const stamp = Date.now().toString(36);
  await openSidebarIfMobile(page);
  await page.getByRole("button", { name: "New chat", exact: true }).click();
  await page.getByLabel("Model", { exact: true }).selectOption("fake:echo");

  // Auto: a greeting goes to Quick, and the reply says why.
  await page.getByLabel("Thinking mode", { exact: true }).selectOption("auto");
  await page.getByLabel("Message", { exact: true }).fill("hello");
  await page.getByRole("button", { name: "Send" }).click();
  const reply = page.locator('article[data-role="assistant"]').last();
  await expect(reply).toHaveAttribute("data-status", "complete");
  const chose = reply.getByText("· Auto: Quick");
  await expect(chose).toBeVisible();
  await expect(chose).toHaveAttribute("title", /small talk/);

  // A second message so the chat has a title of its own to find.
  await page.getByLabel("Message", { exact: true }).fill(`usage check ${stamp}`);
  await page.getByRole("button", { name: "Send" }).click();
  await expect(page.locator('article[data-role="assistant"]').last()).toHaveAttribute("data-status", "complete");

  // The dashboard: the calls are counted per feature and model, the route is listed.
  await openSidebarIfMobile(page);
  await page.getByRole("button", { name: "Usage and cost" }).click();
  const panel = page.getByRole("dialog", { name: "Usage and cost" });
  await expect(panel.getByRole("heading", { name: "Usage and cost" })).toBeVisible();
  const features = panel.getByRole("region", { name: "By feature" });
  await expect(features.getByText("Chat", { exact: true })).toBeVisible();
  await expect(panel.getByRole("region", { name: "By model" }).getByText("Fake echo (test)")).toBeVisible();
  await expect(panel.getByRole("region", { name: "Auto mode" })).toContainText("quick, rules: small talk");
  await expect(panel.getByRole("img", { name: /Spend per day over 30 days/ })).toBeVisible();
  await expect(panel).toContainText("No monthly budget is set");

  // Seven days, and the table view of the chart.
  await panel.getByRole("button", { name: "7 days" }).click();
  await expect(panel.getByRole("button", { name: "7 days" })).toHaveAttribute("aria-pressed", "true");
  await expect(panel.getByRole("img", { name: /over 7 days/ })).toBeVisible();
  await panel.getByText("Show as a table").click();
  await expect(panel.getByRole("columnheader", { name: "Spend" })).toBeVisible();

  // The owner can see everyone's spend (per person, not per chat).
  await panel.getByRole("button", { name: "Everyone" }).click();
  await expect(panel.getByRole("region", { name: "By person" }).getByText("owner")).toBeVisible();
  await expect(panel.getByRole("region", { name: "Top chats" })).toHaveCount(0);

  await panel.getByRole("button", { name: "Close usage" }).click();
  await expect(panel).toHaveCount(0);
});
