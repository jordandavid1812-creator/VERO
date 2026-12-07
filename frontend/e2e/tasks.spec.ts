import { expect, test, type Page } from "@playwright/test";
import { openSidebarIfMobile, signIn } from "./helpers";

async function openTasks(page: Page) {
  await openSidebarIfMobile(page);
  await page.getByRole("button", { name: /^Scheduled tasks/ }).click();
  return page.getByRole("dialog", { name: "Scheduled tasks" });
}

test("scheduled tasks: add from a sentence, run now, pause, edit, approve a queued action, delete", async ({ page }) => {
  page.on("dialog", (d) => void d.accept());
  await signIn(page, "owner");
  const stamp = Date.now().toString(36);

  // One sentence: when, then what.
  let panel = await openTasks(page);
  await panel.getByLabel("New task").fill(`every weekday at 7am, say hello ${stamp}`);
  await panel.getByRole("button", { name: "Add task" }).click();
  const task = panel.getByRole("listitem").filter({ hasText: `say hello ${stamp}` }).first();
  await expect(task).toContainText(/weekday/i);
  await expect(task).toContainText(/Next: /);

  // Run it now and read the result.
  await task.getByRole("button", { name: "Run now" }).click();
  await expect(task).toContainText("Last: done");
  await task.getByRole("button", { name: "Past results" }).click();
  await expect(task.getByRole("list", { name: /^Past results of/ })).toContainText("Echo:");
  await expect(task.getByRole("list", { name: /^Past results of/ })).toContainText("run now");

  // Pause and resume.
  await task.getByRole("button", { name: "Pause" }).click();
  await expect(task).toContainText("Paused");
  await expect(task).toContainText("Not scheduled");
  await task.getByRole("button", { name: "Resume" }).click();
  await expect(task).toContainText(/Next: /);

  // Edit what it does.
  await task.getByRole("button", { name: "Edit" }).click();
  await task.getByLabel("What to do").fill(`say goodbye ${stamp}`);
  await task.getByRole("button", { name: "Save", exact: true }).click();
  const edited = panel.getByRole("listitem").filter({ hasText: `say goodbye ${stamp}` }).first();
  await expect(edited).toBeVisible();

  // A task that tries to write: the run only queues it; nothing is done until approved.
  await page.getByRole("button", { name: "Close scheduled tasks" }).click();
  const title = `From a task ${stamp}`;
  await page.evaluate(
    async ({ title, stamp }) => {
      const token = () => document.cookie.match(/(?:^|;\s*)vero_csrf=([^;]+)/)?.[1] ?? "";
      if (!token()) await fetch("/api/auth/csrf", { credentials: "same-origin" });
      const prompt = `tool: notes_create ${JSON.stringify({ title, content: "written after approval" })}`;
      const r = await fetch("/api/tasks", {
        method: "POST",
        credentials: "same-origin",
        headers: { "content-type": "application/json", "x-csrf-token": decodeURIComponent(token()) },
        body: JSON.stringify({ schedule: "every day at 9", prompt, name: `Writer ${stamp}`, model: "fake:tools" }),
      });
      if (!r.ok) throw new Error(await r.text());
    },
    { title, stamp },
  );
  panel = await openTasks(page);
  const writer = panel.getByRole("listitem", { name: `Writer ${stamp}`, exact: true });
  await writer.getByRole("button", { name: "Run now" }).click();
  const waiting = panel.getByRole("region", { name: "Actions waiting for approval" });
  const card = waiting.getByRole("listitem").filter({ hasText: `Writer ${stamp}` });
  await expect(card).toContainText("notes_create");
  await expect(card).toContainText(title); // the exact input is shown
  await card.getByRole("button", { name: "Approve" }).click();
  await expect(panel.getByRole("status")).toHaveText("Done: notes_create.");
  await expect(card).toHaveCount(0);

  // A daily review: facts from the database, written up with no tools.
  const reviews = panel.getByRole("region", { name: "Reviews" });
  await reviews.getByLabel("Daily review time").fill("18:30");
  const dailyOn = reviews.getByRole("checkbox", { name: "Daily review at" });
  await dailyOn.click(); // saved first, then shown as on
  await expect(dailyOn).toBeChecked();
  const review = panel.getByRole("listitem", { name: "Daily review", exact: true });
  await expect(review).toContainText("18:30");
  await expect(review.getByRole("button", { name: "Edit" })).toHaveCount(0);
  await review.getByRole("button", { name: "Run now" }).click();
  await expect(review).toContainText("Last: done");
  await review.getByRole("button", { name: "Past results" }).click();
  await expect(review.getByRole("list", { name: /^Past results of/ })).toContainText("Waiting for the user");
  await dailyOn.click();
  await expect(dailyOn).not.toBeChecked();
  await expect(review).toContainText("Paused");
  await review.getByRole("button", { name: "Delete" }).click();
  await expect(review).toHaveCount(0);

  // Clean up.
  await writer.getByRole("button", { name: "Delete" }).click();
  await expect(writer).toHaveCount(0);
  await edited.getByRole("button", { name: "Delete" }).click();
  await expect(edited).toHaveCount(0);
});
