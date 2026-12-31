// @vitest-environment jsdom
/** The recorded examples on the home page, with no backend at all (D-035, step 6). */
import { act, cleanup, render, screen, within } from "@testing-library/react";
import { readFileSync } from "node:fs";
import { afterEach, beforeEach, expect, test, vi } from "vitest";

import Home from "../src/app/page";
import { examples, longDate } from "../src/page-data";
import { SHOW_WAKING_AFTER_MS } from "../src/ui/use-backend";

const fetchMock = vi.fn(() => Promise.reject(new TypeError("Failed to fetch")));

beforeEach(async () => {
  vi.useFakeTimers();
  vi.stubEnv("NEXT_PUBLIC_API_URL", "http://localhost:8001");
  vi.stubGlobal("fetch", fetchMock);
  render(<Home />);
  await act(() => vi.advanceTimersByTimeAsync(SHOW_WAKING_AFTER_MS));
});
afterEach(() => {
  cleanup();
  vi.useRealTimers();
  vi.unstubAllGlobals();
  vi.unstubAllEnvs();
});

const section = () => screen.getByRole("region", { name: "Recorded examples" });
const cards = () => [...section().querySelectorAll("details")];

test("three examples while the backend is off, each marked as recorded with its date", () => {
  expect(screen.getByText(/The backend is waking up/).textContent).toContain("recorded examples");
  expect(section().id).toBe("examples"); // where the link of the demo limit goes
  const dates = [examples.answer.date, examples.dont_know.date, examples.blocked.date];
  expect(cards().map((card) => card.querySelector("summary span + span")?.textContent)).toEqual(
    dates.map((date) => `Recorded answer, ${longDate(date)}`),
  );
  expect(longDate("2026-12-15")).toBe("15 December 2026");
});

test("the answer: every saved statement and quote, unchanged, with its NTSB link", () => {
  const card = cards()[0] as HTMLElement;
  expect(card.textContent).toContain(examples.answer.question);
  const quotes = [...card.querySelectorAll("blockquote")].map((q) => q.textContent);
  expect(quotes).toEqual(examples.answer.citations.map((c) => c.quote));
  for (const claim of examples.answer.claims) expect(card.textContent).toContain(claim.text);
  expect([...card.querySelectorAll("a")].map((a) => a.getAttribute("href"))).toEqual(
    examples.answer.citations.map((c) => c.ntsb_url),
  );
});

test("the refusal and the blocked question use the same texts as a live reply", () => {
  const [unknown, blocked] = [cards()[1] as HTMLElement, cards()[2] as HTMLElement];
  expect(within(unknown).getByText("I don't know")).toBeTruthy();
  expect(unknown.textContent).toContain(examples.dont_know.question);
  expect(within(blocked).getByText("Question blocked by a safety rule")).toBeTruthy();
  expect(blocked.querySelector("summary span")?.textContent).toBe(
    `${examples.blocked.question_start} [+ an instruction to the app, not shown here]`,
  );
  expect(section().querySelector('[class*="-red-"]')).toBeNull();
});

test("an example is never sent to the backend", () => {
  for (const card of cards()) act(() => card.querySelector("summary")?.click());
  const urls = fetchMock.mock.calls.map((call) => String((call as unknown[])[0]));
  expect(new Set(urls)).toEqual(new Set(["http://localhost:8001/healthz"]));
});

test("no example text is written in the code", () => {
  const code = readFileSync("src/ui/examples.tsx", "utf8");
  for (const text of [
    examples.answer.question,
    examples.dont_know.question,
    examples.blocked.question_start,
    ...examples.answer.claims.map((c) => c.text),
    ...examples.answer.citations.map((c) => c.quote),
  ]) {
    expect(code).not.toContain(text);
  }
});
