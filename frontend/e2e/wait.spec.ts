/** Waking up, and the wait after a 429. Time is a fake clock, except for the real wake-up. */
import type { Page } from "@playwright/test";

import {
  ask, button, examples, expect, expectSilence, input, openPage, result, test, title, waitLine,
} from "./fixtures";

const DAY_MS = 24 * 3600 * 1000;

/** From here on, time moves only when the test says so. */
async function openWithClock(page: Page) {
  await page.clock.install();
  await openPage(page);
  await page.clock.pauseAt(Date.now() + 3_600_000);
}

test("a sleeping backend: waking up, no question possible, then ready", async ({ page, backend, traffic }) => {
  await backend.start({ wake: 3 });
  await page.goto("/");
  await expect(page.getByText(/^The backend is waking up\./)).toBeVisible();
  await input(page).fill("good");
  await expect(button(page)).toBeDisabled();
  expect(traffic.asks()).toBe(0);

  await expect(button(page)).toBeEnabled();
  await expect(page.getByText(/waking up/)).toHaveCount(0);
  await expect(input(page)).toHaveValue("good"); // typed while it slept
  await button(page).click();
  await expect(title(page)).toHaveText("Answer");
});

test("a backend that stays away: after 3 minutes the visitor decides", async ({ page, backend, traffic }) => {
  await page.clock.install();
  await page.goto("/");
  await expect(page.getByText(/^The backend is waking up\./)).toBeVisible();
  await page.clock.fastForward(180_000);
  await expect(page.getByText(/^The backend does not answer\./)).toBeVisible();
  await expectSilence(page, traffic); // it really stopped

  await backend.start();
  await page.getByRole("button", { name: "Connect again" }).click();
  await expect(button(page)).toBeEnabled();
});

test("the countdown comes from Retry-After, and its end sends nothing", async ({ page, backend, traffic }) => {
  await backend.start();
  await openWithClock(page);
  await ask(page, "429 minute");
  // The page is on another origin: 42 is only known if the browser may read the header.
  await expect(waitLine(page)).toHaveText(/^You can ask again in 42 s\./);
  await page.clock.runFor(1_000);
  await expect(waitLine(page)).toHaveText(/^You can ask again in 41 s\./);
  await page.clock.runFor(40_000);
  await expect(waitLine(page)).toHaveText(/^You can ask again in 1 s\./);

  await expect(button(page)).toHaveAttribute("aria-disabled", "true");
  await button(page).click({ force: true });
  await button(page).press("Enter");
  expect(traffic.asks()).toBe(1);

  await page.clock.runFor(1_000);
  await expect(waitLine(page)).toHaveText(/^You can ask again now\./);
  await expect(button(page)).toHaveAttribute("aria-disabled", "false");
  await page.clock.fastForward(DAY_MS);
  await expectSilence(page, traffic);
  expect(traffic.asks()).toBe(1);

  // The server decides again: one click, one question, a new wait.
  await button(page).click();
  await expect(waitLine(page)).toHaveText(/^You can ask again in 42 s\./);
  expect(traffic.asks()).toBe(2);
});

test("with less motion the page shows no seconds", async ({ page, backend }) => {
  await page.emulateMedia({ reducedMotion: "reduce" });
  await backend.start();
  await openWithClock(page);
  await ask(page, "429 minute");
  await expect(waitLine(page).getByText("You can ask again in 1 minute.")).toBeVisible();
  await expect(waitLine(page).getByText(/\d s\./)).toBeHidden();
});

test("the limit per day counts hours", async ({ page, backend }) => {
  await backend.start();
  await openWithClock(page);
  await ask(page, "429 day");
  await expect(waitLine(page)).toHaveText(/^You can ask again in 5 h 00 min 00 s\./);
  await page.clock.fastForward(3_601_000);
  await expect(waitLine(page)).toHaveText(/^You can ask again in 3 h 59 min 59 s\./);
  await expect(result(page)).toContainText("It starts again in about 4 hours (midnight UTC).");
});

test("the limit of the demo: no seconds, and the link goes to the examples", async ({ page, backend, traffic }) => {
  await backend.start();
  await openWithClock(page);
  await ask(page, "429 demo");
  await expect(waitLine(page)).toHaveText("You can ask again in 5 hours.");
  await page.clock.runFor(5_000);
  await expect(waitLine(page)).toHaveText("You can ask again in 5 hours.");
  await result(page).getByRole("link", { name: "Go to the recorded examples" }).click();
  await expect(page).toHaveURL(/\/#examples$/);
  await expect(examples(page).getByRole("heading", { name: "Recorded examples" })).toBeInViewport();
  await page.clock.fastForward(5 * 3600 * 1000);
  await expect(button(page)).toHaveAttribute("aria-disabled", "false");
  expect(traffic.asks()).toBe(1);
});
