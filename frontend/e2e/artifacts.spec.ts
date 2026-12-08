import { expect, test, type Page } from "@playwright/test";
import { openSidebarIfMobile, signIn } from "./helpers";

// What an HTML app inside the sandbox can reach: each probe reports "blocked" or "open".
const PROBE = `<p id="out">running</p><script>
const r = [];
try { document.cookie; r.push("cookie: open"); } catch (e) { r.push("cookie: blocked"); }
try { localStorage.length; r.push("storage: open"); } catch (e) { r.push("storage: blocked"); }
try { parent.document.title; r.push("parent: open"); } catch (e) { r.push("parent: blocked"); }
fetch("/api/auth/me").then(() => r.push("fetch: open"), () => r.push("fetch: blocked"))
  .finally(() => { document.getElementById("out").textContent = r.join(", "); });
</script>`;

async function newChat(page: Page) {
  await openSidebarIfMobile(page);
  await page.locator('button[title^="New chat"]').click();
}

async function make(page: Page, kind: string, title: string, content: string) {
  await page.getByLabel("Model", { exact: true }).selectOption("fake:tools");
  const call = `tool: artifact_create ${JSON.stringify({ kind, title, content })}`;
  await page.getByLabel("Message", { exact: true }).fill(call);
  await page.getByRole("button", { name: "Send" }).click();
  const panel = page.getByTestId("artifact-panel");
  await expect(panel).toBeVisible();
  await expect(page.locator('article[data-role="assistant"]').last()).toHaveAttribute("data-status", "complete");
  return panel;
}

async function close(page: Page) {
  await page.getByRole("button", { name: "Close artifact" }).click();
  await expect(page.getByTestId("artifact-panel")).toHaveCount(0);
}

test("artifacts: HTML runs sandboxed with no cookies, storage, parent or network", async ({ page }) => {
  await signIn(page, "owner");
  // The frame page itself carries the sandbox and a no-network policy.
  const res = await page.request.get("/api/artifact-frame");
  const csp = res.headers()["content-security-policy"];
  expect(csp).toContain("sandbox allow-scripts");
  expect(csp).not.toContain("allow-same-origin");
  expect(csp).toContain("connect-src 'none'");
  expect(res.headers()["x-frame-options"]).toBe("SAMEORIGIN");

  await newChat(page);
  const panel = await make(page, "html", "Probe", PROBE);
  const frame = panel.getByTestId("artifact-frame");
  await expect(frame).toHaveAttribute("sandbox", "allow-scripts");
  await expect(page.frameLocator('[data-testid="artifact-frame"]').locator("#out")).toHaveText(
    "cookie: blocked, storage: blocked, parent: blocked, fetch: blocked",
  );
});

test("artifacts: diagrams draw in the sandbox; tables and charts in the app", async ({ page }) => {
  await signIn(page, "owner");
  await newChat(page);
  await make(page, "mermaid", "Flow", "flowchart LR\n  A[Plan] --> B[Ship]");
  await expect(page.frameLocator('[data-testid="artifact-frame"]').locator("svg")).toBeVisible({ timeout: 20_000 });
  await expect(page.frameLocator('[data-testid="artifact-frame"]').getByText("Ship")).toBeVisible();
  await close(page);

  await make(page, "table", "Fruit", 'name,qty\napples,3\n"pears, ripe",12');
  const table = page.getByTestId("artifact-table");
  await expect(table.getByRole("cell", { name: "pears, ripe" })).toBeVisible();
  const download = page.waitForEvent("download");
  await page.getByRole("button", { name: "Download CSV" }).click();
  expect((await download).suggestedFilename()).toBe("Fruit.csv");
  await close(page);

  const chart = { type: "bar", title: "Sales", x: ["Jan", "Feb"], series: [{ name: "Sales", values: [10, 32] }] };
  await make(page, "chart", "Sales chart", JSON.stringify(chart));
  await expect(page.getByTestId("artifact-chart")).toBeVisible();
  await page.getByRole("button", { name: "Show data as a table" }).click();
  await expect(page.getByTestId("artifact-table").getByRole("cell", { name: "32" })).toBeVisible();
  // Every artifact of the chat is listed in the header.
  await close(page);
  await expect(page.getByRole("button", { name: "Artifacts, 3" })).toBeVisible();
});

test("artifacts: edit, compare versions, restore, and ask Vero about one", async ({ page }) => {
  await signIn(page, "owner");
  await newChat(page);
  const panel = await make(page, "markdown", "Packing list", "# Packing\n\n- passport\n- charger");
  await expect(panel.getByText("passport")).toBeVisible();

  await panel.getByRole("tab", { name: "Edit" }).click();
  await panel.getByLabel("Artifact content").fill("# Packing\n\n- passport\n- sunscreen");
  await panel.getByRole("button", { name: "Save as version 2" }).click();
  await expect(panel.getByText("sunscreen")).toBeVisible();
  await expect(panel.getByText("Document · v2")).toBeVisible();

  await panel.getByRole("tab", { name: "Versions" }).click();
  await panel.getByRole("button", { name: /^v1/ }).click();
  const diff = panel.getByTestId("artifact-diff");
  await expect(diff).toContainText("charger");
  await expect(diff).toContainText("sunscreen");
  await panel.getByRole("button", { name: "Restore v1" }).click();
  await expect(panel.getByText("charger")).toBeVisible();
  await expect(panel.getByText("Document · v3")).toBeVisible();

  // Ask Vero: the next message carries the artifact, so the model knows which one is meant.
  await panel.getByRole("button", { name: "Ask Vero to change" }).click();
  await expect(page.getByTestId("ask-artifact")).toContainText("Packing list");
  await page.getByLabel("Model", { exact: true }).selectOption("fake:echo");
  await page.getByLabel("Message", { exact: true }).fill("Add a hat");
  await page.getByRole("button", { name: "Send" }).click();
  const reply = page.locator('article[data-role="assistant"]').last();
  await expect(reply).toHaveAttribute("data-status", "complete");
  await expect(reply).toContainText('"Packing list" open');
  await expect(page.getByTestId("ask-artifact")).toHaveCount(0);
});
