import { expect, test } from "@playwright/test";
import { openSidebarIfMobile, signIn } from "./helpers";

test("knowledge graph: review a suggestion, add, merge duplicates, graph view, delete", async ({ page }) => {
  await signIn(page, "owner");
  const stamp = Date.now().toString(36);
  const who = `Ada${stamp}`;
  const project = `Apollo${stamp}`;

  // Vero suggests a fact; nothing is saved yet.
  await openSidebarIfMobile(page);
  await page.getByRole("button", { name: "New chat", exact: true }).click();
  await page.getByLabel("Model", { exact: true }).selectOption("fake:tools");
  const args = { subject: who, subject_kind: "person", predicate: "works_on", object: project, object_kind: "project" };
  await page.getByLabel("Message", { exact: true }).fill(`tool: memory_graph_propose ${JSON.stringify(args)}`);
  await page.getByRole("button", { name: "Send" }).click();
  await expect(page.locator('article[data-role="assistant"]').last()).toHaveAttribute("data-status", "complete");

  await openSidebarIfMobile(page);
  await page.getByRole("button", { name: /^Knowledge graph, \d+ to review$/ }).click();
  const panel = page.getByRole("dialog", { name: "Knowledge graph" });
  const suggestion = panel.getByTestId("graph-suggestion").filter({ hasText: who });
  await expect(suggestion).toContainText(`${who} works on ${project}`);
  await suggestion.getByRole("button", { name: "Save", exact: true }).click();
  await expect(suggestion).toHaveCount(0);
  const entry = panel.getByRole("listitem", { name: who, exact: true });
  await expect(entry).toContainText(`${who} works on ${project}`);

  // A duplicate added by hand is offered for merging.
  await panel.getByLabel("New entry name").fill(who.toLowerCase());
  await panel.getByLabel("New entry kind").selectOption("other"); // the same name and kind is refused outright
  await panel.getByRole("button", { name: "Add entry" }).click();
  await expect(panel.getByRole("listitem", { name: who.toLowerCase(), exact: true })).toBeVisible();
  const dup = panel.getByRole("region", { name: "Possible duplicates" }).getByRole("listitem").filter({ hasText: who });
  await dup.getByRole("button", { name: `Merge into ${who}`, exact: true }).click();
  await expect(panel.getByRole("listitem", { name: who.toLowerCase(), exact: true })).toHaveCount(0);

  // A dated fact by hand.
  await panel.getByLabel("Fact about").selectOption({ label: who });
  await panel.getByLabel("Relation").selectOption("decided");
  await panel.getByLabel("Detail").fill(`ship ${stamp} in spring`);
  await panel.getByLabel("Date").fill("2026-11-02");
  await panel.getByRole("button", { name: "Add fact" }).click();
  await expect(entry).toContainText(`decided “ship ${stamp} in spring”`);
  await expect(entry).toContainText(/(2 Nov|Nov 2),? 2026/); // the day picked, in any time zone

  // The graph view draws the entries; selecting one narrows the list to it.
  await panel.getByRole("button", { name: "Graph", exact: true }).click();
  const node = panel.getByRole("button", { name: `${who}, Person` });
  await expect(node).toBeVisible();
  await node.click();
  await expect(panel.getByTestId("graph-entity")).toHaveCount(1);
  await node.click();

  // Deleting an entry deletes its facts.
  page.once("dialog", (d) => void d.accept());
  await panel.getByRole("button", { name: `Delete ${project}` }).click();
  await expect(panel.getByRole("listitem", { name: project, exact: true })).toHaveCount(0);
  await expect(entry).not.toContainText(`works on ${project}`);
  page.once("dialog", (d) => void d.accept());
  await panel.getByRole("button", { name: `Delete ${who}` }).click();
  await expect(entry).toHaveCount(0);
  await panel.getByRole("button", { name: "Close knowledge graph" }).click();
});
