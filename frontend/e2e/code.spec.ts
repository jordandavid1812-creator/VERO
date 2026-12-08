import { expect, test } from "@playwright/test";
import { openSidebarIfMobile, signIn } from "./helpers";

const CODE = [
  "import pandas as pd",
  "import matplotlib.pyplot as plt",
  "d = pd.read_csv('/data/sales.csv')",
  "print('total', int(d.total.sum()))",
  "d.plot.bar(x='month', y='total')",
  "plt.savefig('chart.png')",
].join("\n");

test("code runner: asks first, shows the code, returns a chart; a chat can be trusted", async ({ page }) => {
  await signIn(page, "owner");
  const tools = await page.request.get("/api/tools");
  const names = ((await tools.json()) as { tools: { name: string }[] }).tools.map((t) => t.name);
  test.skip(!names.includes("python_run"), "the code runner image isn't built on this machine");

  await openSidebarIfMobile(page);
  await page.locator('button[title^="New chat"]').click();
  await page.getByLabel("Model", { exact: true }).selectOption("fake:tools");
  await page.getByLabel("Attach files input").setInputFiles({
    name: "sales.csv",
    mimeType: "text/csv",
    buffer: Buffer.from("month,total\nJan,10\nFeb,32\n"),
  });
  await expect(page.getByTestId("pending-file")).toHaveAttribute("data-status", "ready", { timeout: 20_000 });
  const call = `tool: python_run ${JSON.stringify({ code: CODE, files: ["sales.csv"] })}`;
  await page.getByLabel("Message", { exact: true }).fill(call);
  await page.getByRole("button", { name: "Send" }).click();

  // Running code always asks first, showing the exact program and files.
  const card = page.getByTestId("approval-card");
  await expect(card).toBeVisible();
  await expect(card.getByTestId("action-preview")).toContainText("no internet");
  await expect(card.getByTestId("action-preview")).toContainText("plt.savefig('chart.png')");
  await card.getByRole("button", { name: "Allow and trust code in this chat" }).click();

  const reply = page.locator('article[data-role="assistant"]').last();
  await expect(reply).toHaveAttribute("data-status", "complete", { timeout: 60_000 });
  await expect(reply).toContainText("total 42");
  await reply.getByRole("button", { name: /Ran Python code/ }).click();
  const chart = reply.getByRole("img", { name: "chart.png" });
  await expect(chart).toBeVisible();
  expect(await chart.evaluate((el) => (el as HTMLImageElement).naturalWidth)).toBeGreaterThan(100);

  // Trusted: the next run goes without a click, and the trust can be taken back.
  const banner = page.getByRole("status").filter({ hasText: "Code runs without asking in this chat" });
  await expect(banner).toBeVisible();
  await page.getByLabel("Message", { exact: true }).fill(`tool: python_run ${JSON.stringify({ code: "print(6*7)" })}`);
  await page.getByRole("button", { name: "Send" }).click();
  const second = page.locator('article[data-role="assistant"]').last();
  await expect(second).toHaveAttribute("data-status", "complete", { timeout: 60_000 });
  await expect(second).toContainText("42");
  await expect(page.getByTestId("approval-card")).toHaveCount(0);
  await banner.getByRole("button", { name: "Stop trusting" }).click();
  await expect(banner).toHaveCount(0);
});
