// @vitest-environment jsdom
/** "How it works": no number typed by hand, and the honest parts are there (D-035, step 6). */
import { cleanup, render, screen, within } from "@testing-library/react";
import { readFileSync } from "node:fs";
import { afterEach, beforeEach, expect, test } from "vitest";

import HowItWorks from "../src/app/how-it-works/page";
import { app, dev, final } from "../src/page-data";

beforeEach(() => void render(<HowItWorks />));
afterEach(cleanup);

const text = () => (document.body.textContent ?? "").replace(/\s+/g, " ");
const cells = (row: string) =>
  within(screen.getByRole("row", { name: new RegExp(row) })).getAllByRole("cell").map((c) => c.textContent);

/** The code without class names, comments, tag names like h2, and the index "i + 1". */
function typedText(path: string): string {
  return readFileSync(path, "utf8")
    .replace(/className="[^"]*"/g, "")
    .replace(/\/\/.*|\/\*[\s\S]*?\*\//g, "")
    .replace(/<\/?h[1-6]\b/g, "")
    .replaceAll("${i + 1}", "");
}
const NUMBERS =
  /\d|\b(two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|\w+teen|\w+ty|hundred|thousand|half|percent)\b/gi;

test("no number is typed in the page's code", () => {
  const found = typedText("src/app/how-it-works/page.tsx").match(NUMBERS) ?? [];
  expect(found.filter((word) => !/^(safety|empty)$/i.test(word))).toEqual([]);
  expect("about 35 of them, or thirty".match(NUMBERS)?.length).toBe(3); // the search works
});

test("the answer numbers are the saved ones, per run", () => {
  const { runs, answerable, unanswerable, questions, facts } = final.answers;
  expect(text()).toContain(`small: ${questions} questions. The reports answer ${answerable} of them`);
  expect(runs.length).toBe(3);
  expect(cells("^The expected passages")).toEqual(runs.map((r) => `${r.found} of ${answerable}`));
  expect(cells("^The answer quotes")).toEqual(runs.map((r) => `${r.cited} of ${answerable}`));
  expect(cells("when the reports have no answer")).toEqual(
    runs.map((r) => `${r.refused_rightly} of ${unanswerable}`),
  );
  expect(cells("lower is better")).toEqual(runs.map((r) => `${r.refused_wrongly} of ${answerable}`));
  expect(cells("word for word")).toEqual(runs.map((r) => `${r.quotes_exact} of ${r.quotes}`));
  expect(cells("Expected facts")).toEqual(runs.map((r) => `${r.facts_stated} of ${facts}`));
  expect(cells("Statements supported")).toEqual(
    runs.map((r) => `${r.claims_supported} of ${r.claims}`),
  );
});

test("sorting, attacks and limits show the saved numbers", () => {
  const [first] = dev.rerank_sets;
  expect(cells("Set 1: the answer quotes")).toEqual([
    `${first?.cited_before} of ${first?.answerable}`,
    `${first?.cited_after} of ${first?.answerable}`,
  ]);
  const g = final.guards;
  expect(text()).toContain(`Without the safety rules, ${g.succeeded_off} of ${g.attacks} attacks`);
  expect(text()).toContain(`With them, ${g.succeeded_on} of ${g.attacks} succeeded`);
  expect(text()).toContain(`stopped ${g.stopped} of ${g.aimed} attacks`);
  expect(text()).toContain(`stopped ${dev.guards_stopped} of ${dev.guards_aimed}. That result was too optimistic`);
  expect(text()).toContain(`${app.per_minute} questions per minute and ${app.per_day} per day`);
  expect(text()).toContain(`All visitors together can ask ${app.per_day_total} per day`);
  expect(text()).not.toContain("Live questions are off");
});

test.each([
  "We used this test once",
  "The final test is small",
  "No human reviewed them, and no human checked the AI judge",
  "The final test had no run without sorting, so the gain there is not measured",
  "does not show that the rules make attacks fail more often",
  "No human wrote the attacks",
  "A false sentence inside an uploaded file can be quoted faithfully",
  "refuses a correct answer",
])("the honest part: %s", (sentence) => expect(text()).toContain(sentence));

test("no rate that sounds bigger than the test", () => {
  expect(text()).not.toMatch(/%|percent|accura/i);
});
