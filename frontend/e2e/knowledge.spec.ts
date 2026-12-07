import { expect, test } from "@playwright/test";
import { openSidebarIfMobile, signIn } from "./helpers";

// 1x1 PNG
const PNG = Buffer.from(
  "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg==",
  "base64",
);

test("knowledge base upload, cited search, chat attachments", async ({ page }) => {
  await signIn(page, "owner");
  const stamp = Date.now().toString(36);

  // 1) Create a knowledge base and upload a document.
  await openSidebarIfMobile(page);
  await page.getByRole("button", { name: "Knowledge", exact: true }).click();
  const panel = page.getByRole("dialog", { name: "Knowledge" });
  await panel.getByLabel("Knowledge base name").fill(`Home ${stamp}`);
  await panel.getByRole("button", { name: "Create" }).click();
  await panel.getByLabel("Upload documents").setInputFiles({
    name: `wifi-${stamp}.txt`,
    mimeType: "text/plain",
    buffer: Buffer.from(`The wifi password ${stamp} is written inside the blue folder.`),
  });
  await expect(panel.getByTestId("document")).toHaveAttribute("data-status", "ready", { timeout: 20_000 });
  // A file that lies about its type is refused with a clear message.
  await panel.getByLabel("Upload documents").setInputFiles({
    name: "fake.pdf",
    mimeType: "application/pdf",
    buffer: Buffer.from("MZ this is not a pdf"),
  });
  await expect(panel.getByRole("alert")).toContainText("does not look like a PDF");
  await panel.getByRole("button", { name: "Close knowledge" }).click();

  // 2) knowledge_search returns a cited passage; the source opens the passage.
  await page.getByLabel("Model", { exact: true }).selectOption("fake:tools");
  await page.getByLabel("Message", { exact: true }).fill(`tool: knowledge_search {"query": "wifi password ${stamp}"}`);
  await page.getByRole("button", { name: "Send" }).click();
  const reply = page.locator('article[data-role="assistant"]').last();
  await expect(reply).toHaveAttribute("data-status", "complete");
  const source = reply.getByRole("list", { name: "Sources" }).getByRole("button").first();
  await expect(source).toContainText(`[S1] wifi-${stamp}.txt`);
  await source.click();
  const dialog = page.getByRole("dialog", { name: "Source passage" });
  await expect(dialog).toContainText(`The wifi password ${stamp}`);
  await dialog.getByRole("button", { name: "Close passage" }).click();

  // 3) Attach a text file and an image to a new chat.
  await openSidebarIfMobile(page);
  await page.getByRole("button", { name: "New chat", exact: true }).click();
  await page.getByLabel("Model", { exact: true }).selectOption("fake:echo");
  await page.getByLabel("Attach files input").setInputFiles([
    { name: "brief.md", mimeType: "text/markdown", buffer: Buffer.from(`# Brief ${stamp}\n\nBudget is 4200.`) },
    { name: "dot.png", mimeType: "image/png", buffer: PNG },
  ]);
  const chips = page.getByTestId("pending-file");
  await expect(chips).toHaveCount(2);
  await expect(chips.first()).toHaveAttribute("data-status", "ready", { timeout: 20_000 });
  await expect(chips.last()).toHaveAttribute("data-status", "ready");
  await page.getByLabel("Message", { exact: true }).fill("Summarize the files");
  await page.getByRole("button", { name: "Send" }).click();
  const echo = page.locator('article[data-role="assistant"]').last();
  await expect(echo).toHaveAttribute("data-status", "complete");
  await expect(echo).toContainText(`Budget is 4200.`);
  await expect(echo).toContainText("[images: dot.png]");
  await expect(chips).toHaveCount(0);
  const sent = page.locator('article[data-role="user"]').last();
  await expect(sent.getByRole("img", { name: "dot.png" })).toBeVisible();
  await expect(sent).toContainText("brief.md");
});

test("large files upload in chunks; the API alone sets the limit", async ({ page }) => {
  await signIn(page, "owner");
  const stamp = Date.now().toString(36);
  await openSidebarIfMobile(page);
  await page.getByRole("button", { name: "Knowledge", exact: true }).click();
  const panel = page.getByRole("dialog", { name: "Knowledge" });
  await panel.getByLabel("Knowledge base name").fill(`Large ${stamp}`);
  await panel.getByRole("button", { name: "Create" }).click();
  // 30 MB: above the web server's 10 MB body buffer and the old 25 MB build-time limit.
  // The API in this run allows 40 MB (set on the API only, no web rebuild).
  const line = Buffer.from(`Large file ${stamp} line of text for chunk testing.\n`);
  const big = Buffer.alloc(30 * 1024 * 1024, line);
  await panel.getByLabel("Upload documents").setInputFiles({ name: "big.txt", mimeType: "text/plain", buffer: big });
  const doc = panel.getByTestId("document");
  await expect(doc).toHaveCount(1, { timeout: 30_000 });
  await expect(doc).toContainText("30.0 MB");
  await expect(doc).toHaveAttribute("data-status", "ready", { timeout: 60_000 });
  // Above the API's limit: refused up front with a clear message.
  await panel.getByLabel("Upload documents").setInputFiles({
    name: "huge.txt",
    mimeType: "text/plain",
    buffer: Buffer.alloc(41_000_000, line),
  });
  await expect(panel.getByRole("alert")).toContainText("at most 40 MB");
  await expect(doc).toHaveCount(1);
  page.once("dialog", (d) => void d.accept());
  await panel.getByRole("button", { name: "Back to knowledge bases" }).click();
  await panel.getByRole("button", { name: `Delete Large ${stamp}` }).click();
});
