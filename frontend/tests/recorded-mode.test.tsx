// @vitest-environment jsdom
/** The public demo without live questions (D-036). The other tests run in live mode. */
import { cleanup, render, screen } from "@testing-library/react";
import { readFileSync } from "node:fs";
import { afterEach, beforeEach, expect, test, vi } from "vitest";

import HowItWorks from "../src/app/how-it-works/page";
import Home from "../src/app/page";
import { checkLive } from "../src/config";
import { app, examples } from "../src/page-data";
import { RUN_LOCALLY } from "../src/ui/live-off";

const fetchMock = vi.fn(() => Promise.reject(new TypeError("Failed to fetch")));
const text = () => (document.body.textContent ?? "").replace(/\s+/g, " ");

beforeEach(() => {
  vi.useFakeTimers();
  vi.stubEnv("NEXT_PUBLIC_LIVE", "off"); // and no NEXT_PUBLIC_API_URL
  vi.stubGlobal("fetch", fetchMock);
});
afterEach(() => {
  cleanup();
  vi.useRealTimers();
  vi.unstubAllGlobals();
  vi.unstubAllEnvs();
});

test("only on and off are allowed, and without the setting the page is live", () => {
  expect([undefined, "on", "off"].map(checkLive)).toEqual([true, true, false]);
  for (const wrong of ["", "OFF", "false", "0"]) expect(() => checkLive(wrong)).toThrow(/on" or "off/);
});

test("home: a clear message and the three examples, no form, no notice, no call", async () => {
  render(<Home />);
  await vi.advanceTimersByTimeAsync(300_000);
  expect(screen.getByRole("heading", { name: "Live questions are off in this public demo" })).toBeTruthy();
  expect(screen.getByRole("region", { name: "Recorded examples" }).querySelectorAll("details").length).toBe(3);
  expect(text()).toContain(examples.answer.question);
  expect(document.querySelectorAll("form, textarea, input, button").length).toBe(0);
  expect(text()).not.toMatch(/is sent to|Google|backend|question limit|The reports/);
  expect(text()).not.toContain("Ask about");
  expect(fetchMock).not.toHaveBeenCalled();
});

test("the link goes to a section that is in the README", () => {
  render(<Home />);
  expect(screen.getByRole("link", { name: /How to run it locally/ }).getAttribute("href")).toBe(RUN_LOCALLY);
  const [repo, section] = RUN_LOCALLY.split("#");
  expect(repo).toBe("https://github.com/sifat5398/ntsb-report-qa");
  const headings = [...readFileSync("../README.md", "utf8").matchAll(/^## (.+)$/gm)];
  const names = headings.map(([, name]) => name?.toLowerCase().replaceAll(" ", "-"));
  expect(names).toContain(section);
});

test("how it works: live questions are off, and no limit that nobody can reach", () => {
  render(<HowItWorks />);
  expect(text()).toContain("Live questions are off in this public demo.");
  expect(text()).toContain(`The app knows only these ${app.reports} reports`);
  expect(text()).not.toMatch(/per day|per minute|Each visitor/);
});
