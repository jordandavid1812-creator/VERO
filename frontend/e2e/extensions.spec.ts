import { expect, test } from "@playwright/test";
import { openSidebarIfMobile, signIn } from "./helpers";

test("skills: create one, pick it with /, and Vero can read it", async ({ page }) => {
  await signIn(page, "owner");
  const name = `report-${Date.now().toString(36)}`;
  await openSidebarIfMobile(page);
  await page.getByRole("button", { name: "Skills", exact: true }).click();
  const panel = page.getByRole("dialog", { name: "Skills" });
  await panel.getByRole("button", { name: "New skill" }).click();
  await panel.getByLabel("Skill name").fill(name);
  await panel.getByLabel("Skill description").fill("Write my weekly report");
  await panel.getByLabel("Skill instructions").fill("Use three headings: Done, Next, Blocked.");
  await panel.getByRole("button", { name: "Create skill" }).click();
  await expect(panel.locator(`[data-testid="skill"][data-name="${name}"]`)).toBeVisible();
  await panel.getByRole("button", { name: "Close skills" }).click();

  // Typing "/" offers the skill; Enter picks it.
  await openSidebarIfMobile(page);
  await page.getByRole("button", { name: "New chat", exact: true }).click();
  await page.getByLabel("Model", { exact: true }).selectOption("fake:tools");
  const message = page.getByLabel("Message", { exact: true });
  await message.fill(`/${name.slice(0, -1)}`);
  const list = page.getByRole("listbox", { name: "Skills" });
  await expect(list.getByRole("option", { name: new RegExp(`/${name}`) })).toBeVisible();
  await message.press("Enter");
  await expect(message).toHaveValue(`/${name} `);
  await expect(list).toBeHidden();

  // The model reads the skill with skill_use.
  await message.fill(`tool: skill_use {"name": "${name}"}`);
  await page.getByRole("button", { name: "Send" }).click();
  const last = page.locator('article[data-role="assistant"]').last();
  await expect(last).toHaveAttribute("data-status", "complete");
  await expect(last).toContainText("Use three headings: Done, Next, Blocked.");
});

test("connections: approve a tool, then Vero can use it", async ({ page }) => {
  await signIn(page, "owner");
  await openSidebarIfMobile(page);
  await page.getByRole("button", { name: "Settings" }).click();
  const settings = page.getByRole("dialog", { name: "Settings" });
  const server = settings.locator('[data-testid="mcp-server"][data-name="demo"]');
  await expect(server.getByTestId("mcp-status")).toHaveText("Connected", { timeout: 30_000 });
  const add = server.locator('[data-testid="mcp-tool"][data-name="add"]');
  if ((await add.getAttribute("data-state")) !== "approved") {
    await expect(add).toHaveAttribute("data-state", "new");
    await add.getByRole("button", { name: "Approve demo tool add" }).click();
  }
  await expect(server.locator('[data-testid="mcp-tool"][data-name="add"]')).toHaveAttribute(
    "data-state",
    "approved",
  );
  // Other tools stay off until reviewed.
  await expect(server.locator('[data-testid="mcp-tool"][data-name="echo"]')).toHaveAttribute("data-state", "new");
  await expect(settings.getByTestId("hooks")).toContainText("No hooks are configured.");
  // Reloading unchanged files keeps the connection and the approval.
  await settings.getByRole("button", { name: "Reload files" }).click();
  await expect(server.getByTestId("mcp-status")).toHaveText("Connected");
  await expect(server.locator('[data-testid="mcp-tool"][data-name="add"]')).toHaveAttribute("data-state", "approved");
  await settings.getByRole("button", { name: "Close settings" }).click();

  await openSidebarIfMobile(page);
  await page.getByRole("button", { name: "New chat", exact: true }).click();
  await page.getByLabel("Model", { exact: true }).selectOption("fake:tools");
  await page.getByLabel("Message", { exact: true }).fill('tool: mcp_demo_add {"a": 2, "b": 3}\ntool: mcp_demo_echo {"text": "x"}');
  await page.getByRole("button", { name: "Send" }).click();
  const last = page.locator('article[data-role="assistant"]').last();
  await expect(last).toHaveAttribute("data-status", "complete");
  const addStep = last.locator('[data-testid="tool-step"][data-tool="mcp_demo_add"]');
  await expect(addStep).toHaveAttribute("data-status", "done");
  await expect(addStep).toContainText("Connection tool: demo add");
  // Not approved: refused.
  await expect(last.locator('[data-testid="tool-step"][data-tool="mcp_demo_echo"]')).toHaveAttribute(
    "data-status",
    "error",
  );
  await expect(last).toContainText("mcp_demo_echo: ERROR The tool 'mcp_demo_echo' is not available in this chat.");
});

test("connection prompt: the owner approves it, then a person starts it with /", async ({ page }) => {
  await signIn(page, "owner");
  await openSidebarIfMobile(page);
  await page.getByRole("button", { name: "Settings" }).click();
  const settings = page.getByRole("dialog", { name: "Settings" });
  const server = settings.locator('[data-testid="mcp-server"][data-name="demo"]');
  await expect(server.getByTestId("mcp-status")).toHaveText("Connected", { timeout: 30_000 });
  const prompt = server.locator('[data-testid="mcp-tool"][data-name="@prompt/greeting"]');
  await expect(prompt).toContainText("started only by a person");
  if ((await prompt.getAttribute("data-state")) !== "approved") {
    await prompt.getByRole("button", { name: "Approve demo prompt /demo-greeting" }).click();
  }
  await expect(server.locator('[data-testid="mcp-tool"][data-name="@prompt/greeting"]')).toHaveAttribute(
    "data-state",
    "approved",
  );
  await settings.getByRole("button", { name: "Close settings" }).click();

  // It is listed under Skills, with how to use it.
  await openSidebarIfMobile(page);
  await page.getByRole("button", { name: "Skills", exact: true }).click();
  const panel = page.getByRole("dialog", { name: "Skills" });
  const row = panel.locator('[data-testid="skill"][data-name="demo-greeting"]');
  await expect(row).toContainText("From demo");
  await expect(row.getByTestId("prompt-usage")).toHaveText("Type /demo-greeting followed by the name");
  await panel.getByRole("button", { name: "Close skills" }).click();

  await openSidebarIfMobile(page);
  await page.getByRole("button", { name: "New chat", exact: true }).click();
  await page.getByLabel("Model", { exact: true }).selectOption("fake:echo");
  await page.getByLabel("Message", { exact: true }).fill("/demo-greeting Ada");
  await page.getByRole("button", { name: "Send" }).click();
  const last = page.locator('article[data-role="assistant"]').last();
  await expect(last).toHaveAttribute("data-status", "complete");
  await expect(last).toContainText("Write a warm two-line greeting for Ada.");
  await expect(last).toContainText("from the connection 'demo'");
});
