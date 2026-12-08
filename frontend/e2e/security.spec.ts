import { expect, test, type Page } from "@playwright/test";
import { openSidebarIfMobile, signIn } from "./helpers";

async function openSettings(page: Page) {
  await openSidebarIfMobile(page);
  await page.getByRole("button", { name: "Settings" }).click();
  return page.getByRole("dialog", { name: "Settings" });
}

// Put the shared server's tool policy back, even when a step fails.
test.afterEach(async ({ page }) => {
  await page
    .evaluate(async () => {
      const token = decodeURIComponent(document.cookie.match(/(?:^|;\s*)vero_csrf=([^;]+)/)?.[1] ?? "");
      await fetch("/api/security/tool-policy/notes_create", {
        method: "PUT",
        credentials: "same-origin",
        headers: { "content-type": "application/json", "x-csrf-token": token },
        body: JSON.stringify({ effect: "default" }),
      });
    })
    .catch(() => undefined);
});

test("approval policy: protected actions are listed, the owner blocks a tool for everyone", async ({ page }) => {
  await signIn(page, "owner");
  const settings = await openSettings(page);
  const policy = settings.getByTestId("tool-policy");
  const always = policy.getByRole("list", { name: "Always asks" });
  await expect(always).toContainText("Send an email");
  await expect(always).toContainText("Deleted a note");

  // Block "Created a note" for everyone.
  await policy.getByText(/Other tools/).click();
  await policy.getByLabel("Policy for Created a note").selectOption("deny");
  await expect(policy.getByLabel("Policy for Created a note")).toHaveValue("deny");
  // Sending can't be allowed: only Ask or Block are offered.
  const send = policy.getByLabel("Policy for Send an email");
  await expect(send.locator("option")).toHaveText(["Ask", "Block"]);
  await settings.getByRole("button", { name: "Close settings" }).click();

  // The server enforces it in a chat.
  await openSidebarIfMobile(page);
  await page.getByRole("button", { name: "New chat", exact: true }).first().click();
  await page.getByLabel("Model", { exact: true }).selectOption("fake:tools");
  await page.getByLabel("Message", { exact: true }).fill('tool: notes_create {"title": "x", "content": "y"}');
  await page.getByRole("button", { name: "Send" }).click();
  const reply = page.locator('article[data-role="assistant"]').last();
  await expect(reply).toHaveAttribute("data-status", "complete");
  await expect(reply).toContainText("tool policy");
});

test("connections: every stored credential is listed in one place", async ({ page }) => {
  await signIn(page, "owner");
  const settings = await openSettings(page);
  const list = settings.getByTestId("connections-list");
  await expect(list).toContainText("Access expires and must be connected again");
  // The e2e server holds no service credentials (nothing that would call out).
  await expect(list).toContainText("Nothing is connected.");
});
