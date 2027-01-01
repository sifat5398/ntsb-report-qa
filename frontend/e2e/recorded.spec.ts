/** The public demo in recorded mode (D-036): only static files, whatever the visitor does. */
import type { Page, Response } from "@playwright/test";

import { API, PAGE } from "./addresses";
import { examples, expect, test } from "./fixtures";

// Here the backend's address is as foreign as any other: the guard of every test fails on it.
test.use({ allowed: [PAGE] });

/**
 * Every reply must be a file of the site. A call like GET /healthz to our own host is a 404.
 * HEAD: Next.js asks if its own page exists before it loads it.
 */
function watch(page: Page) {
  const wrong: string[] = [];
  const seen: string[] = [];
  page.on("response", (response: Response) => {
    const line = `${response.status()} ${response.request().method()} ${response.url()}`;
    seen.push(line);
    if (!/^200 (GET|HEAD) /.test(line) || !response.url().startsWith(`${PAGE}/`)) wrong.push(line);
  });
  return { wrong, seen };
}

test("the guard sees a call to the backend", async ({ page, traffic }) => {
  const { wrong } = watch(page);
  await page.goto("/");
  await page.evaluate(async (api) => {
    await fetch(`${api}/healthz`).catch(() => null);
    await fetch("http://localhost:8000/v1/documents").catch(() => null); // the real one's port
    await fetch("/healthz");
  }, API);
  expect(traffic.foreign).toEqual([`GET ${API}/healthz`, "GET http://localhost:8000/v1/documents"]);
  expect(wrong).toEqual([`404 GET ${PAGE}/healthz`]);
  traffic.foreign = []; // expected here; in any other test the guard fails
});

test("a whole visit asks for static files only", async ({ page, traffic }) => {
  const { wrong, seen } = watch(page);
  await page.clock.install();
  await page.goto("/");
  await expect(page.getByRole("heading", { name: "Live questions are off in this public demo" })).toBeVisible();
  await expect(page.locator("form, textarea, input, button")).toHaveCount(0);
  await expect(page.getByText(/is sent to Google|waking up/)).toHaveCount(0);

  const cards = examples(page).getByRole("group");
  await expect(cards).toHaveCount(3);
  for (const card of await cards.all()) await card.locator("summary").click();
  await expect(cards.nth(0).locator("blockquote").first()).toBeVisible();

  await page.getByRole("link", { name: "How it works" }).click();
  await expect(page.getByText(/^Live questions are off in this public demo\./)).toBeVisible();
  await expect(page.getByText(/per day/)).toHaveCount(0);
  await page.getByRole("link", { name: "Examples" }).click();
  await expect(cards).toHaveCount(3);

  for (let minute = 0; minute < 5; minute++) {
    await page.clock.runFor(60_000);
    await page.waitForTimeout(50); // a call needs real time to start
  }
  await page.reload();
  await page.waitForLoadState("networkidle");
  expect(seen.length).toBeGreaterThan(0);
  expect(wrong).toEqual([]);
  expect(traffic.requests.filter((request) => !/^(GET|HEAD) \//.test(request))).toEqual([]);
});
