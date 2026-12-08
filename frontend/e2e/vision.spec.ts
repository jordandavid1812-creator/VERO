import { expect, test } from "@playwright/test";
import { openSidebarIfMobile, signIn } from "./helpers";

test("vision: a pasted screenshot is attached, scaled down and seen by the model", async ({ page }) => {
  await signIn(page, "owner");
  await openSidebarIfMobile(page);
  await page.locator('button[title^="New chat"]').click();
  await expect(page.getByText("How can I help today?")).toBeVisible();
  const box = page.getByLabel("Message", { exact: true });
  await box.click();
  // Paste a wide screenshot (as the clipboard gives it: a file called image.png).
  await box.evaluate(async (el) => {
    const canvas = document.createElement("canvas");
    canvas.width = 3000;
    canvas.height = 1000;
    const ctx = canvas.getContext("2d")!;
    ctx.fillStyle = "#3b82f6";
    ctx.fillRect(0, 0, 3000, 1000);
    const blob: Blob = await new Promise((r) => canvas.toBlob((b) => r(b!), "image/png"));
    const dt = new DataTransfer();
    dt.items.add(new File([blob], "image.png", { type: "image/png" }));
    el.dispatchEvent(new ClipboardEvent("paste", { clipboardData: dt, bubbles: true, cancelable: true }));
  });
  const chip = page.getByTestId("pending-file");
  await expect(chip).toHaveCount(1, { timeout: 20_000 }); // re-encoding a big image can be slow under load
  await expect(chip).toHaveAttribute("data-status", "ready", { timeout: 20_000 });
  await expect(chip).toContainText(/pasted-\d{8}-\d{6}\.png/);
  await expect(box).toHaveValue(""); // nothing pasted as text

  await box.fill("What is in this screenshot?");
  await page.getByRole("button", { name: "Send" }).click();
  const reply = page.locator('article[data-role="assistant"]').last();
  await expect(reply).toContainText(/\[images: pasted-\d{8}-\d{6}\.png\]/);
  const img = page.locator('article[data-role="user"]').last().getByRole("img");
  await expect(img).toBeVisible();
  const width = await img.evaluate((el) => (el as HTMLImageElement).naturalWidth);
  expect(width).toBe(2576);
});
