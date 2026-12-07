import { expect, test, type Page } from "@playwright/test";
import { openSidebarIfMobile, signIn } from "./helpers";

async function openWatchers(page: Page) {
  await openSidebarIfMobile(page);
  await page.getByRole("button", { name: /^Watchers/ }).click();
  return page.getByRole("dialog", { name: "Watchers" });
}

test("watchers: private addresses refused, a name pointing inside is paused, news is shown", async ({ page }) => {
  page.on("dialog", (d) => void d.accept());
  await signIn(page, "owner");
  const stamp = Date.now().toString(36);
  let panel = await openWatchers(page);
  const form = panel.getByRole("form", { name: "New watcher" });

  // A private address is refused before anything is fetched.
  await form.getByLabel("Page address").fill("http://127.0.0.1:8000/healthz");
  await form.getByRole("button", { name: "Add watcher" }).click();
  await expect(panel.getByRole("alert")).toContainText("not reachable");

  // A name that resolves to this machine passes the form check, but the fetch refuses to
  // connect, so the watcher is paused and you're told.
  await form.getByLabel("Page address").fill(`http://localhost:8000/healthz?${stamp}`);
  await form.getByLabel("Tell me about").selectOption("keyword");
  await form.getByLabel("Word or phrase").fill("ok");
  await form.getByLabel("Check").selectOption("1440");
  await form.getByRole("button", { name: "Add watcher" }).click();
  const card = panel.getByRole("listitem", { name: 'localhost: "ok"' }).filter({ hasText: stamp });
  await expect(card).toContainText("every day");
  await card.getByRole("button", { name: "Check now" }).click();
  // (The background check may have got there first: reopen until it shows.)
  await expect(async () => {
    await page.getByRole("button", { name: "Close watchers" }).click();
    panel = await openWatchers(page);
    await expect(panel.getByRole("listitem", { name: 'localhost: "ok"' }).filter({ hasText: stamp })).toContainText(
      "Paused",
      { timeout: 1000 },
    );
  }).toPass({ timeout: 45_000 });
  const again = panel.getByRole("listitem", { name: 'localhost: "ok"' }).filter({ hasText: stamp });
  await expect(again).toContainText("not reachable");
  const noticed = panel.getByRole("region", { name: "What your watchers noticed" });
  await expect(noticed).toContainText("Paused");

  // News is counted in the sidebar until read.
  await page.getByRole("button", { name: "Close watchers" }).click();
  await openSidebarIfMobile(page);
  await expect(page.getByRole("button", { name: /^Watchers, \d+ new$/ })).toBeVisible();
  panel = await openWatchers(page);
  await panel.getByRole("button", { name: "Mark all as read" }).click();
  await expect(panel.getByRole("button", { name: "Mark all as read" })).toHaveCount(0);

  // Clean up.
  await panel.getByRole("listitem", { name: 'localhost: "ok"' }).filter({ hasText: stamp }).getByRole("button", { name: "Delete" }).click();
  await expect(panel.getByRole("listitem", { name: 'localhost: "ok"' }).filter({ hasText: stamp })).toHaveCount(0);
});
