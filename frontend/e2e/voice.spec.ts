import { expect, test, type Page } from "@playwright/test";
import { openSidebarIfMobile, signIn } from "./helpers";

// The API runs with the fake speech providers: every recording is "heard" as this sentence,
// and replies are spoken as a quiet tone (a quarter second per word).
const HEARD = "Hello Vero, this is the test microphone.";

async function newChat(page: Page) {
  await openSidebarIfMobile(page);
  await page.locator('button[title^="New chat"]').click();
  await page.getByLabel("Model", { exact: true }).selectOption("fake:echo");
}

test("voice: push to talk shows the transcript, sends it, speaks the reply; a tap interrupts", async ({ page }) => {
  await signIn(page, "owner");
  await newChat(page);
  const mic = page.getByRole("button", { name: "Talk to Vero" });
  await expect(mic).toBeVisible();
  await mic.click(); // tap: recording starts (the microphone opens only now)
  const live = page.getByTestId("voice-live");
  await expect(live).toBeVisible();
  // The live transcript appears while still recording (never kept on the server).
  await expect(page.getByTestId("voice-transcript")).toHaveText(HEARD, { timeout: 15_000 });
  await page.getByRole("button", { name: "Stop recording and send" }).click();

  const userMsg = page.locator('article[data-role="user"]').last();
  await expect(userMsg).toContainText(HEARD);
  const reply = page.locator('article[data-role="assistant"]').last();
  await expect(reply).toHaveAttribute("data-status", "complete");
  await expect(reply).toContainText(`Echo: ${HEARD}`);

  // The reply is read aloud; tapping Stop interrupts it at once.
  const speakingBar = page.getByTestId("speaking");
  await expect(speakingBar).toBeVisible();
  await speakingBar.getByRole("button", { name: "Stop speaking" }).click();
  await expect(speakingBar).toHaveCount(0);
  await expect(live).toHaveCount(0); // push to talk: the microphone is closed again
});

test("voice: hands-free hears speech by itself and talking over Vero interrupts it", async ({ page }) => {
  await signIn(page, "owner");
  await newChat(page);
  await page.getByRole("button", { name: "Hands-free" }).click();
  await expect(page.getByRole("button", { name: "Hands-free" })).toHaveAttribute("aria-pressed", "true");

  // The fake microphone "speaks" for 1.6 s every 4 s: that utterance is sent by itself.
  const reply = page.locator('article[data-role="assistant"]').first();
  await expect(reply).toContainText(`Echo: ${HEARD}`, { timeout: 30_000 });
  // The next utterance arrives while the reply is still being spoken: it stops the speech and
  // becomes the next message.
  await expect(page.getByTestId("voice-transcript")).toHaveText(/You interrupted Vero/, { timeout: 30_000 });
  await expect(page.locator('article[data-role="user"]')).toHaveCount(2, { timeout: 30_000 });
  await page.getByTestId("voice-live").getByRole("button", { name: "Turn off" }).click();
  await expect(page.getByRole("button", { name: "Hands-free" })).toHaveAttribute("aria-pressed", "false");
});
