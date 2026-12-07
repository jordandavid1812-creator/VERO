import { expect, test, type Page } from "@playwright/test";
import { openSidebarIfMobile, resetOwnerState, signIn } from "./helpers";

// The fake:tools model runs each "tool: <name> <json>" line through the real
// backend ToolRuntime (permission evaluation, approval pause, audit, wrapping).

async function sendTools(page: Page, lines: string[]) {
  await page.getByLabel("Message", { exact: true }).fill(lines.join("\n"));
  await page.getByRole("button", { name: "Send" }).click();
}

// An "Always allow" rule left behind by a failed attempt would skip the approval card on
// the retry, so rules are cleared before and after.
test.afterEach(async ({ page }) => {
  await resetOwnerState(page).catch(() => undefined);
});

test("tool steps, approve, deny, always allow, rule removal", async ({ page }) => {
  await signIn(page, "owner");
  await resetOwnerState(page);
  await page.getByLabel("Model", { exact: true }).selectOption("fake:tools");
  // Starter cards fill the composer; they never send on their own.
  await page.getByRole("button", { name: /Plan my day/ }).click();
  await expect(page.getByLabel("Message", { exact: true })).toHaveValue(/to-dos and reminders/);
  await expect(page.locator("article")).toHaveCount(0);
  const stamp = Date.now().toString(36);

  // 1) A safe tool runs without asking; a write tool pauses for approval.
  await sendTools(page, [
    'tool: calculator {"expression": "6 * 7"}',
    `tool: notes_create {"title": "E2E ${stamp}", "content": "from playwright"}`,
  ]);
  const card = page.getByTestId("approval-card");
  await expect(card).toBeVisible();
  await expect(card).toContainText("Created a note");
  await expect(card).toContainText(`E2E ${stamp}`);
  await expect(card.getByTestId("approval-risk")).toContainText("Changes your saved data");
  await expect(page).toHaveTitle(/Approval needed/);
  const reply = page.locator('article[data-role="assistant"]').last();
  await expect(reply.locator('[data-tool="calculator"]')).toHaveAttribute("data-status", "done");
  await card.getByRole("button", { name: "Allow once" }).click();
  await expect(card).toHaveCount(0);
  await expect(reply).toHaveAttribute("data-status", "complete");
  await expect(reply.locator('[data-tool="notes_create"]')).toHaveAttribute("data-status", "done");
  await expect(reply).toContainText("calculator: 6 * 7 = 42");
  await expect(page).toHaveTitle("Vero");
  await expect(reply.getByRole("button", { name: "Copy", exact: true })).toBeVisible();

  // Steps are collapsible and show input and result.
  await reply.locator('[data-tool="calculator"] button').first().click();
  await expect(reply.locator('[data-tool="calculator"]')).toContainText('"expression": "6 * 7"');

  // 2) Deny.
  await sendTools(page, [`tool: notes_create {"title": "Denied ${stamp}"}`]);
  await page.getByTestId("approval-card").getByRole("button", { name: "Deny" }).click();
  const denied = page.locator('article[data-role="assistant"]').last();
  await expect(denied).toHaveAttribute("data-status", "complete");
  await expect(denied.locator('[data-tool="notes_create"]')).toHaveAttribute("data-status", "error");
  await expect(denied).toContainText("The user denied this tool call.");

  // 3) Always allow: approves now and adds a rule, so the next call does not ask.
  await sendTools(page, [`tool: notes_create {"title": "Allowed ${stamp}"}`]);
  await page.getByTestId("approval-card").getByRole("button", { name: "Always allow" }).click();
  await expect(page.locator('article[data-role="assistant"]').last()).toHaveAttribute("data-status", "complete");
  await sendTools(page, [`tool: notes_create {"title": "Auto ${stamp}"}`]);
  const auto = page.locator('article[data-role="assistant"]').last();
  await expect(auto).toHaveAttribute("data-status", "complete");
  await expect(auto.locator('[data-tool="notes_create"]')).toHaveAttribute("data-status", "done");
  await expect(page.getByTestId("approval-card")).toHaveCount(0);

  // A long run of steps folds into one summary line once the reply is done.
  await sendTools(page, Array(4).fill('tool: calculator {"expression": "1 + 1"}'));
  const many = page.locator('article[data-role="assistant"]').last();
  await expect(many).toHaveAttribute("data-status", "complete");
  const summary = many.getByRole("button", { name: /Used 4 tools/ });
  await expect(summary).toHaveAttribute("aria-expanded", "false");
  await expect(many.getByTestId("tool-step")).toHaveCount(0);
  await summary.click();
  await expect(many.getByTestId("tool-step")).toHaveCount(4);

  // History keeps the steps after a reload.
  await page.reload();
  await expect(page.getByLabel("Message", { exact: true })).toBeVisible();
  await openSidebarIfMobile(page);
  await page.getByRole("list", { name: "Chat list" }).getByRole("button").first().click();
  const saved = page.locator('article[data-role="assistant"]');
  await expect(saved.first().locator('[data-tool="calculator"]')).toHaveAttribute("data-status", "done");
  await expect(saved.nth(1).locator('[data-tool="notes_create"]')).toHaveAttribute("data-status", "error");

  // 4) The rule is listed in Settings and can be removed again.
  await openSidebarIfMobile(page);
  await page.getByRole("button", { name: "Settings" }).click();
  const tools = page.getByRole("region", { name: "Tools and permissions" });
  const rules = tools.getByRole("list", { name: "Permission rules" });
  await expect(rules).toContainText("Created a note");
  await rules.getByRole("button", { name: "Remove" }).first().click();
  await expect(tools.getByText("No rules yet.")).toBeVisible();
  await expect(tools.getByRole("radio", { name: /Ask \(recommended\)/ })).toBeChecked();
  await page.getByRole("button", { name: "Close settings" }).click();
});
