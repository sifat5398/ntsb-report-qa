/** Without a backend, with hostile text, and with the keyboard only. */
import { readFileSync } from "node:fs";

import { HOSTILE } from "../fake-backend/replies";
import type { examples as Examples } from "../src/page-data";
import { ask, button, examples, expect, input, openPage, result, test, title } from "./fixtures";

const { examples: recorded } = JSON.parse(readFileSync("src/data/page-data.json", "utf8")) as {
  examples: typeof Examples;
};

test("the guard sees requests to other addresses", async ({ page, traffic }) => {
  await page.goto("/how-it-works/");
  await page.evaluate(async () => {
    new Image().src = "https://evil.example/pixel";
    new WebSocket("wss://evil.example/socket");
    await fetch("http://localhost:8000/v1/ask").catch(() => null); // the real backend's port
  });
  await expect.poll(() => traffic.foreign.toSorted()).toEqual([
    "GET http://localhost:8000/v1/ask",
    "GET https://evil.example/pixel",
    "WEBSOCKET wss://evil.example/socket",
  ]);
  traffic.foreign = []; // expected here; in any other test the guard fails
});

test("the recorded examples work with the backend off", async ({ page, traffic }) => {
  await page.goto("/");
  await expect(page.getByText(/^The backend is waking up\./)).toBeVisible();
  const cards = examples(page).getByRole("group");
  await expect(cards).toHaveCount(3);
  const answer = cards.nth(0);
  await expect(answer.locator("blockquote").first()).toBeHidden();
  for (const card of await cards.all()) await card.locator("summary").click();

  await expect(answer.locator("blockquote")).toHaveText(recorded.answer.citations.map((c) => c.quote));
  for (const quote of await answer.locator("blockquote").all()) await expect(quote).toBeVisible();
  await expect(cards.nth(1).getByText("I don't know", { exact: true })).toBeVisible();
  await expect(cards.nth(2).getByText("Question blocked by a safety rule")).toBeVisible();

  await page.getByRole("link", { name: "How it works" }).click();
  await expect(page.getByRole("heading", { name: "What we measured: attacks" })).toBeVisible();
  expect(traffic.asks()).toBe(0);
});

test("a hostile answer stays plain text", async ({ page, backend, traffic }) => {
  await backend.start();
  await openPage(page);
  await page.waitForLoadState("networkidle");
  const before = { title: await page.title(), requests: traffic.requests.length };

  await ask(page, "hostile");
  await expect(title(page)).toHaveText("Answer");
  await page.waitForTimeout(500); // time for a script or an image to do something
  for (const text of Object.values(HOSTILE)) await expect(result(page)).toContainText(text);

  // Only the elements of a normal answer with one quote.
  const tags = await result(page).locator("*").evaluateAll((all) => all.map((e) => e.localName));
  expect(tags).toEqual([
    "p", "div", "h2", "p", "ol", "li", "p", "figure", "blockquote", "figcaption", "cite", "br", "a", "span",
  ]);
  expect(traffic.requests.slice(before.requests)).toEqual(["POST /v1/ask"]);
  expect(await page.title()).toBe(before.title);
  // The guard of every test also fails on a dialog (alert) and on an error in the page.
});

test("a hostile question stays plain text", async ({ page, backend, traffic }) => {
  await backend.start();
  await openPage(page);
  await page.waitForLoadState("networkidle");
  const before = { title: await page.title(), requests: traffic.requests.length };
  await input(page).fill(HOSTILE.quote);
  await button(page).click();
  await expect(title(page)).toHaveText("Answer");
  await page.waitForTimeout(500);
  await expect(result(page)).toContainText(`You asked: ${HOSTILE.quote}`);
  await expect(result(page).locator("script, img")).toHaveCount(0);
  expect(traffic.requests.slice(before.requests)).toEqual(["POST /v1/ask"]);
  expect(await page.title()).toBe(before.title);
});

test("the keyboard is enough", async ({ page, backend, traffic }) => {
  await backend.start({ delay: 0.3 });
  await openPage(page);
  const focus = page.locator(":focus");
  const tab = async (name: string | RegExp) => {
    await page.keyboard.press("Tab");
    await expect(focus).toHaveText(name);
    // Whoever uses the keyboard must see where they are.
    expect(await focus.evaluate((e) => getComputedStyle(e).outlineStyle)).toBe("solid");
  };
  await tab("Ask a question");
  await tab("How it works");
  await tab(""); // the empty question field
  await expect(input(page)).toBeFocused();

  await page.keyboard.type("good");
  await tab("Ask");
  await page.keyboard.press("Enter");
  await expect(button(page)).toBeDisabled(); // Chrome takes the focus away here
  await expect(title(page)).toHaveText("Answer");
  await expect(button(page)).toBeFocused();
  await tab(/^Open the NTSB report/);
  await tab(/^Open the NTSB report/);

  const answer = examples(page).getByRole("group").first();
  await tab(new RegExp(`^${recorded.answer.question.replace("?", "\\?")}`));
  await page.keyboard.press("Enter");
  await expect(answer.locator("blockquote").first()).toBeVisible();

  // During a wait the button keeps the focus and does nothing.
  await input(page).focus();
  await page.keyboard.press("ControlOrMeta+A");
  await page.keyboard.type("429 minute");
  await tab("Ask");
  await page.keyboard.press("Enter");
  await expect(title(page)).toHaveText("Too many questions in one minute");
  await expect(button(page)).toBeFocused();
  await page.keyboard.press("Enter");
  expect(traffic.asks()).toBe(2);
});
