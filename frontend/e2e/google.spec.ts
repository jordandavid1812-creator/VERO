import { expect, test, type Page } from "@playwright/test";
import { openSidebarIfMobile, signIn } from "./helpers";

async function openSettings(page: Page) {
  await openSidebarIfMobile(page);
  await page.getByRole("button", { name: "Settings" }).click();
  return page.getByRole("dialog", { name: "Settings" });
}

test("connected accounts: Google stays off until the operator sets up a client", async ({ page }) => {
  await signIn(page, "owner");
  const settings = await openSettings(page);
  const accounts = settings.getByRole("region", { name: "Connected accounts" });
  await expect(accounts).toContainText("Google isn't set up on this server");
  await expect(accounts.getByRole("button", { name: "Connect Google" })).toHaveCount(0);

  // A sign-in that comes back declined is reported, and the address is cleaned up.
  await page.goto("/?integration=google&result=declined");
  await expect(page.getByText("Google wasn't connected (you declined).")).toBeVisible();
  await expect(page).toHaveURL(/\/$/);
});
