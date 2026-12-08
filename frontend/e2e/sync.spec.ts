import { expect, test } from "@playwright/test";
import { openSidebarIfMobile, signIn } from "./helpers";

test("notes and files: an Obsidian vault is copied read-only, synced and removed", async ({ page }) => {
  await signIn(page, "owner");
  await openSidebarIfMobile(page);
  await page.getByRole("button", { name: "Settings" }).click();
  const section = page.getByRole("dialog", { name: "Settings" }).getByRole("region", { name: "Notes and files" });
  await expect(section).toContainText("Vero only reads");

  const form = section.getByRole("form", { name: "Add a synced source" });
  await form.getByRole("combobox", { name: "Add a source" }).selectOption("obsidian");
  await form.getByRole("combobox", { name: "Vault", exact: true }).selectOption("notes");
  await form.getByRole("textbox", { name: "Name (optional)" }).fill("Garden notes");
  await form.getByRole("button", { name: "Add Obsidian" }).click();

  const source = section.getByRole("listitem", { name: "Obsidian: Garden notes" });
  await expect(source).toBeVisible();
  await source.getByRole("button", { name: "Sync now" }).click();
  await expect(source).toContainText("2 items", { timeout: 30_000 });
  await expect(source).toContainText("2 added");

  await source.getByRole("button", { name: "Pause" }).click();
  await expect(source).toContainText("Paused");

  page.once("dialog", (d) => void d.accept());
  await source.getByRole("button", { name: "Remove Garden notes" }).click();
  await expect(source).toHaveCount(0);
});
