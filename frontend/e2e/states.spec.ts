/** Every state after a question, in a real browser against the fake backend (D-035, step 7). */
import type { Scenario } from "../fake-backend/replies";
import { ask, button, expect, expectSilence, input, openPage, result, test, title } from "./fixtures";

type State = { title: string; text: string; red?: true };

// "satisfies" below: a new scenario of the fake backend does not compile without a test.
const STATES = {
  model_refused: { title: "I don't know", text: "did not find the answer" },
  invalid_citation: { title: "The answer could not be verified", text: "not match it to an exact quote" },
  blocked_question: { title: "Question blocked by a safety rule", text: "contains instructions" },
  blocked_answer: { title: "Answer blocked by a safety rule", text: "did not pass a safety check" },
  "413": { title: "The question is too long", text: "at most 500 characters" },
  "422": { title: "Please check your question", text: "1 to 500 characters" },
  "429 minute": { title: "Too many questions in one minute", text: "It is still in the field above." },
  "429 day": {
    title: "You have reached your question limit for today",
    text: "It starts again in about 5 hours (midnight UTC).",
  },
  "429 demo": {
    title: "The demo has reached its question limit for today",
    text: "All visitors share this limit.",
  },
  "503": { title: "Not available right now", text: "Your question was not answered." },
} satisfies Record<Exclude<Scenario, "good" | "hostile" | "timeout">, State>;

const color = (element: Element) => getComputedStyle(element).color;

for (const [name, state] of Object.entries(STATES)) {
  test(`state: ${name}`, async ({ page, backend, traffic }) => {
    await page.clock.install();
    await backend.start();
    await openPage(page);
    await ask(page, name as Scenario);
    await expect(title(page)).toHaveText(state.title);
    await expect(result(page)).toContainText(state.text);
    await expect(result(page).getByRole("listitem")).toHaveCount(0);
    await expect(input(page)).toHaveValue(name); // the question is still there
    expect(await title(page).evaluate(color)).toBe(await page.locator("body").evaluate(color));
    await expectSilence(page, traffic);
    expect(traffic.asks()).toBe(1);
  });
}

test("state: answer, after a visible wait", async ({ page, backend, traffic }) => {
  await backend.start({ delay: 0.5 });
  await openPage(page);
  await ask(page, "good");
  await expect(title(page)).toHaveText("Searching the reports…");
  await expect(button(page)).toBeDisabled();
  await expect(title(page)).toHaveText("Answer");
  await expect(result(page).getByRole("listitem")).toHaveCount(2);
  await expect(result(page).locator("blockquote")).toHaveText([
    "The invented airplane had 12 gallons of fuel at departure.",
    "The invented pilot was not injured.",
  ]);
  const links = result(page).getByRole("link");
  await expect(links).toHaveCount(2);
  for (const link of await links.all()) {
    expect(await link.getAttribute("href")).toMatch(/^https:\/\/data\.ntsb\.gov\//);
  }
  expect(traffic.asks()).toBe(1);
});

test("state: no connection", async ({ page, backend, traffic }) => {
  await page.clock.install();
  await backend.start();
  await openPage(page);
  await backend.stop();
  await ask(page, "good");
  await expect(title(page)).toHaveText("No connection to the backend");
  expect(await title(page).evaluate(color)).not.toBe(await page.locator("body").evaluate(color));
  await expect(button(page)).toBeEnabled();
  await expectSilence(page, traffic);
  expect(traffic.asks()).toBe(1);
});

test("state: timeout after 60 seconds", async ({ page, backend, traffic }) => {
  await page.clock.install();
  // The fake clock does not know AbortSignal.timeout, so here it runs on setTimeout, which it knows.
  await page.addInitScript(() => {
    AbortSignal.timeout = (ms) => {
      const controller = new AbortController();
      setTimeout(() => controller.abort(new DOMException("", "TimeoutError")), ms);
      return controller.signal;
    };
  });
  await backend.start();
  await openPage(page);
  await page.clock.pauseAt(Date.now() + 3_600_000);
  await ask(page, "timeout");
  await expect.poll(() => traffic.asks()).toBe(1);
  await page.clock.runFor(59_900);
  await expect(title(page)).toHaveText("Searching the reports…");
  await page.clock.runFor(200);
  await expect(title(page)).toHaveText("The answer took too long");
  expect(await title(page).evaluate(color)).not.toBe(await page.locator("body").evaluate(color));
  await expectSilence(page, traffic);
  expect(traffic.asks()).toBe(1);
});
