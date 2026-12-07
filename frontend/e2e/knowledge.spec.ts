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
  await page.getByRole("button", { name: "+ New chat" }).click();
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

test("large uploads pass through the web server proxy intact", async ({ page }) => {
  await signIn(page, "owner");
  const csrf = (await page.context().cookies()).find((c) => c.name === "vero_csrf")?.value ?? "";
  const kb = await page.request.post("/api/knowledge", {
    data: { name: "Large files" },
    headers: { "x-csrf-token": csrf },
  });
  expect(kb.status()).toBe(201);
  const { id } = await kb.json();
  const body = Buffer.alloc(12 * 1024 * 1024, "lorem ipsum dolor sit amet\n");
  const res = await page.request.post(`/api/knowledge/${id}/documents?name=big.txt`, {
    data: body,
    headers: { "x-csrf-token": csrf, "content-type": "application/octet-stream" },
  });
  expect(res.status(), await res.text()).toBe(201);
  expect((await res.json()).size_bytes).toBe(body.length);
  await page.request.delete(`/api/knowledge/${id}`, { headers: { "x-csrf-token": csrf } });
});
