import { expect, test, type Page } from "@playwright/test";
import { openSidebarIfMobile, signIn } from "./helpers";

async function csrf(page: Page): Promise<string> {
  const cookies = await page.context().cookies();
  return decodeURIComponent(cookies.find((c) => c.name === "vero_csrf")?.value ?? "");
}

/** A document for Research to find (e2e has no web search; the user's documents count). */
async function addDocument(page: Page, stamp: string) {
  const headers = { "x-csrf-token": await csrf(page) };
  const kb = await page.request.post("/api/knowledge", { data: { name: `Research ${stamp}` }, headers });
  expect(kb.ok()).toBe(true);
  const kid = (await kb.json()).id as string;
  const text =
    `Background: heat pumps ${stamp} cut household gas use by half in the trial. ` +
    "Latest figures and criticism follow next year.";
  const doc = await page.request.post(`/api/knowledge/${kid}/documents?name=trial-${stamp}.txt`, {
    data: text,
    headers: { ...headers, "content-type": "text/plain" },
  });
  expect(doc.status()).toBe(201);
  const id = (await doc.json()).id as string;
  await expect
    .poll(async () => (await (await page.request.get(`/api/documents/${id}`)).json()).status, { timeout: 15_000 })
    .toBe("ready");
}

test("deep research: plan, live steps, a cited report saved as a note, Markdown export", async ({ page }) => {
  await signIn(page, "owner");
  const stamp = Date.now().toString(36);
  await addDocument(page, stamp);

  await openSidebarIfMobile(page);
  await page.locator('button[title^="New chat"]').click();
  const toggle = page.getByRole("button", { name: "Research", exact: true });
  await expect(toggle).toHaveAttribute("aria-pressed", "false");
  await toggle.click();
  await expect(toggle).toHaveAttribute("aria-pressed", "true");
  const box = page.getByLabel("Message", { exact: true });
  await expect(box).toHaveAttribute("placeholder", "What should Vero research?");
  await box.fill(`heat pumps ${stamp} gas use`);
  await page.getByRole("button", { name: "Send" }).click();

  const reply = page.locator('article[data-role="assistant"]').last();
  await expect(reply).toHaveAttribute("data-status", "complete", { timeout: 30_000 });
  // The steps: a plan, one line per sub-question, then the report.
  await reply.getByRole("button", { name: /Used \d+ tools/ }).click();
  await expect(reply.locator('[data-tool="research_plan"]')).toHaveCount(1);
  await expect(reply.locator('[data-tool="research_question"]')).toHaveCount(3);
  await expect(reply.locator('[data-tool="research_report"]')).toHaveAttribute("data-status", "done");
  // The report: sections, a checked quote from the document, its source, no made-up citation.
  await expect(reply.getByRole("heading", { name: "Evidence" })).toBeVisible();
  await expect(reply.getByRole("heading", { name: "Sources", exact: true })).toBeVisible();
  await expect(reply).toContainText(`Your document: trial-${stamp}.txt`);
  await expect(reply).toContainText(`heat pumps ${stamp} cut household gas use`);
  await expect(reply).not.toContainText("[99]");
  await expect(reply).toContainText("Saved to your notes");

  // Export as Markdown.
  const download = page.waitForEvent("download");
  await reply.getByRole("button", { name: "Markdown" }).click();
  const file = await download;
  expect(file.suggestedFilename()).toMatch(/^Research heat pumps .+\.md$/);
  await expect(reply.getByRole("button", { name: "PDF" })).toBeVisible();
});
