import { expect, test, type Page } from "@playwright/test";
import { SETUP_CODE } from "../playwright.config";

const PASSWORD = "e2e correct horse battery";

// One owner account per run; projects run sequentially (workers: 1), so the
// first test to arrive creates it and later ones sign in.
async function signIn(page: Page, username: string) {
  await page.goto("/");
  const setup = page.getByRole("form", { name: "setup" });
  const login = page.getByRole("form", { name: "login" });
  await expect(setup.or(login)).toBeVisible();
  if (await setup.isVisible()) {
    await page.getByLabel("Username").fill(username);
    await page.getByLabel("Password").fill(PASSWORD);
    await page.getByLabel("Setup code").fill(SETUP_CODE);
    await page.getByRole("button", { name: "Create account" }).click();
  } else {
    await page.getByLabel("Username").fill(username);
    await page.getByLabel("Password").fill(PASSWORD);
    await page.getByRole("button", { name: "Sign in" }).click();
  }
  await expect(page.getByLabel("Message", { exact: true })).toBeVisible();
}

async function openSidebarIfMobile(page: Page) {
  const toggle = page.getByRole("button", { name: "Open chats" });
  const drawer = page.getByRole("complementary", { name: "Chats" });
  if ((await toggle.isVisible()) && (await drawer.getAttribute("data-open")) !== "true") {
    await toggle.click();
  }
}

test("main chat flow: stream, title, history, markdown, search, presets, logout", async ({ page }) => {
  const cspErrors: string[] = [];
  page.on("console", (msg) => {
    if (msg.type() === "error" && /content security policy/i.test(msg.text())) cspErrors.push(msg.text());
  });

  // Security headers on the HTML document.
  const res = await page.goto("/");
  const csp = res?.headers()["content-security-policy"] ?? "";
  expect(csp).toMatch(/script-src 'self' 'nonce-[A-Za-z0-9+/=]+' 'strict-dynamic'/);
  expect(csp).toContain("frame-ancestors 'none'");
  expect(res?.headers()["x-content-type-options"]).toBe("nosniff");

  await signIn(page, "owner");
  const stamp = Date.now().toString(36);

  // 1) streaming reply
  await page.getByLabel("Message", { exact: true }).fill(`hello from playwright ${stamp}`);
  await page.keyboard.press("Enter");
  const reply = page.locator('article[data-role="assistant"]').last();
  await expect(reply).toContainText(`Echo: hello from playwright ${stamp} (history=0)`);
  await expect(reply).toHaveAttribute("data-status", "complete");

  // 2) background title
  await expect(page.getByTestId("chat-title")).toHaveText(/^Hello From Playwright /, { timeout: 10_000 });

  // 3) history is sent on the next turn
  await page.getByLabel("Message", { exact: true }).fill("second turn");
  await page.getByRole("button", { name: "Send" }).click();
  await expect(page.locator('article[data-role="assistant"]').last()).toContainText("(history=2)");
  await expect(page.getByTestId("chat-cost")).toHaveText("$0.0021");

  // 4) markdown + code highlighting via the model picker
  await page.getByLabel("Model", { exact: true }).selectOption("fake:markdown");
  await page.getByLabel("Message", { exact: true }).fill("show me markdown");
  await page.keyboard.press("Enter");
  const md = page.locator('article[data-role="assistant"]').last();
  await expect(md.locator("strong")).toHaveText("bold");
  await expect(md.locator("pre code")).toContainText("print('hello from vero')");
  await expect(md.locator("pre code.hljs")).toHaveCount(1);
  await expect(md.locator("li")).toHaveCount(2);

  // 5) search across chats
  await openSidebarIfMobile(page);
  await page.getByRole("button", { name: "+ New chat" }).click();
  await expect(page.getByTestId("chat-title")).toHaveText("New chat");
  await openSidebarIfMobile(page);
  await page.getByLabel("Search chats").fill(stamp);
  const results = page.getByRole("list", { name: "Search results" });
  await expect(results.getByRole("button")).toHaveCount(1);
  await results.getByRole("button").first().click();
  await expect(page.locator('article[data-role="user"]').first()).toContainText(stamp);

  // 6) presets: create one and start a chat with it
  await openSidebarIfMobile(page);
  await page.getByLabel("Search chats").fill("");
  await page.getByRole("button", { name: "Presets" }).click();
  await page.getByRole("button", { name: "New preset" }).click();
  await page.getByLabel("Preset name").fill(`Pirate ${stamp}`);
  await page.getByLabel("System prompt").fill("Talk like a pirate.");
  await page.getByRole("button", { name: "Save preset" }).click();
  await expect(page.getByRole("dialog", { name: "Presets" })).toContainText(`Pirate ${stamp}`);
  await page.getByRole("button", { name: "Close presets" }).click();
  await openSidebarIfMobile(page);
  await page.getByRole("button", { name: "+ New chat" }).click();
  await page.getByLabel("Preset", { exact: true }).selectOption({ label: `Pirate ${stamp}` });
  await page.getByLabel("Model", { exact: true }).selectOption("fake:echo");
  await page.getByLabel("Message", { exact: true }).fill("ahoy");
  await page.keyboard.press("Enter");
  await expect(page.locator('article[data-role="assistant"]').last()).toContainText("Echo: ahoy");

  // 7) sign out and back in
  await openSidebarIfMobile(page);
  await page.getByRole("button", { name: "Sign out" }).click();
  await expect(page.getByRole("form", { name: "login" })).toBeVisible();
  await signIn(page, "owner");

  expect(cspErrors).toEqual([]);
});

test("wrong password shows a generic error", async ({ page }) => {
  await signIn(page, "owner"); // ensures the owner exists
  await openSidebarIfMobile(page);
  await page.getByRole("button", { name: "Sign out" }).click();
  await page.getByLabel("Username").fill("owner");
  await page.getByLabel("Password").fill("definitely wrong");
  await page.getByRole("button", { name: "Sign in" }).click();
  await expect(page.getByRole("alert").filter({ hasText: /\S/ })).toHaveText(
    "Invalid username or password",
  );
});
