import { expect, test } from "@playwright/test";
import { openSidebarIfMobile, signIn } from "./helpers";

test("telegram: a one-time pairing code, and the webhook refuses a wrong secret", async ({ page }) => {
  await signIn(page, "owner");
  await openSidebarIfMobile(page);
  await page.getByRole("button", { name: "Settings" }).click();
  const tg = page.getByRole("dialog", { name: "Settings" }).getByRole("region", { name: "Connected accounts" });
  await expect(tg).toContainText("Messages from Telegram accounts that aren't paired are ignored");

  await tg.getByRole("button", { name: "Pair Telegram" }).click();
  const box = tg.getByLabel("Pairing code");
  await expect(box).toContainText(/\/start [A-Z2-9]{8}/);
  const code = (await box.locator("code").innerText()).replace("/start ", "");
  await expect(box.getByRole("link", { name: "Open in Telegram" })).toHaveAttribute(
    "href",
    `https://t.me/vero_e2e_bot?start=${code}`,
  );
  await box.getByRole("button", { name: "I've sent it" }).click();
  await expect(tg.getByRole("alert")).toHaveText("Not paired yet. Send the code to the bot, then try again.");
  await expect(box).toBeVisible();

  // Anyone can reach the webhook address, but without the secret it does nothing.
  const forged = await page.request.post("/api/telegram/webhook", {
    headers: { "X-Telegram-Bot-Api-Secret-Token": "guess" },
    data: { update_id: 1, message: { text: `/start ${code}`, from: { id: 1 }, chat: { id: 1, type: "private" } } },
  });
  expect(forged.status()).toBe(401);
});
