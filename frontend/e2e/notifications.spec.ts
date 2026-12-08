import { expect, test, type Page } from "@playwright/test";
import { openSidebarIfMobile, signIn } from "./helpers";

async function openSettings(page: Page) {
  await openSidebarIfMobile(page);
  await page.getByRole("button", { name: "Settings" }).click();
  return page.getByRole("dialog", { name: "Settings" });
}

test("notifications: service worker and CSP, test notification in the bell, quiet hours, a task's channels", async ({ page }) => {
  page.on("dialog", (d) => void d.accept());
  await signIn(page, "owner");

  // The service worker is served from this origin and allowed by the CSP, nothing else.
  const res = await page.request.get("/");
  expect(res.headers()["content-security-policy"]).toContain("worker-src 'self'");
  const sw = await page.request.get("/sw.js");
  expect(sw.ok()).toBe(true);
  expect(sw.headers()["content-type"]).toContain("javascript");
  expect(await sw.text()).toContain("sameOriginPath");

  // Settings, Notifications: send a test, set and clear quiet hours.
  const settings = await openSettings(page);
  const section = settings.getByRole("region", { name: "Notifications" });
  await section.scrollIntoViewIfNeeded();
  await expect(section.getByText("Send them to")).toBeVisible();
  await section.getByRole("button", { name: "Send a test" }).click();
  await expect(section.getByRole("status")).toHaveText("Sent a test notification.");
  await section.getByLabel("Quiet from").fill("22:00");
  await section.getByLabel("Quiet until").fill("07:00");
  await section.getByRole("button", { name: "Save", exact: true }).click();
  await expect(section.getByRole("status")).toHaveText("Quiet hours saved.");
  await section.getByRole("button", { name: "Turn off" }).click();
  await expect(section.getByRole("status")).toHaveText("Quiet hours are off.");
  await settings.getByRole("button", { name: "Close settings" }).click();

  // The bell shows it; opening the list marks everything read.
  if (await page.getByRole("complementary", { name: "Chats" }).getAttribute("data-open") === "true") {
    await page.keyboard.press("Escape");
  }
  const bell = page.getByRole("button", { name: /^Notifications, \d+ unread$/ });
  await expect(bell).toBeVisible({ timeout: 15_000 });
  await bell.click();
  const list = page.getByRole("region", { name: "Notifications list" });
  await expect(list).toContainText("Test notification");
  await expect(list).toContainText("Notifications from Vero work.");
  await page.keyboard.press("Escape");
  await expect(list).toHaveCount(0);
  await expect(page.getByRole("button", { name: "Notifications", exact: true })).toBeVisible();

  // A task chooses where its runs are sent.
  await openSidebarIfMobile(page);
  await page.getByRole("button", { name: /^Scheduled tasks/ }).click();
  const panel = page.getByRole("dialog", { name: "Scheduled tasks" });
  const stamp = Date.now().toString(36);
  await panel.getByLabel("New task").fill(`every day at 8am, say hi ${stamp}`);
  await panel.getByRole("button", { name: "Add task" }).click();
  const task = panel.getByRole("listitem").filter({ hasText: `say hi ${stamp}` }).first();
  const picker = task.getByRole("combobox", { name: /^Notifications for / });
  await expect(picker).toHaveValue("default");
  await picker.selectOption("none");
  await expect(picker).toHaveValue("none");
  await task.getByRole("button", { name: "Delete" }).click();
  await expect(task).toHaveCount(0);
});
