// @vitest-environment jsdom
/** The whole page against the fake backend's replies, one test per state (D-035, step 4). */
import { act, cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, expect, test, vi } from "vitest";

import { DOCUMENTS, HOSTILE, reply, SCENARIOS, type Scenario } from "../fake-backend/replies";
import { QuestionPage } from "../src/ui/question-page";
import { GIVE_UP_AFTER_MS, PING_AGAIN_AFTER_MS, SHOW_WAKING_AFTER_MS } from "../src/ui/use-backend";

type Call = { endpoint: string; body: string };
let calls: Call[] = [];
let asleep: "no" | "hangs" | "refuses" = "no";
let held: (() => void) | null = null; // set: questions wait until it is called
let hold = false;

const asks = () => calls.filter((c) => c.endpoint === "POST /v1/ask");
const pings = () => calls.filter((c) => c.endpoint === "GET /healthz");

async function fakeFetch(url: string, init: RequestInit = {}): Promise<Response> {
  const { pathname } = new URL(url);
  const method = init.method ?? "GET";
  const body = typeof init.body === "string" ? init.body : "";
  calls.push({ endpoint: `${method} ${pathname}`, body });
  const answer = reply(method, pathname, body);
  if (asleep === "refuses") throw new TypeError("Failed to fetch");
  if (hold && method === "POST") await new Promise<void>((resolve) => (held = resolve));
  if (asleep === "hangs" || answer === null) {
    return new Promise((_resolve, reject) => {
      init.signal?.addEventListener("abort", () => reject(new Error("aborted")));
    });
  }
  return new Response(JSON.stringify(answer.body), answer);
}

beforeEach(() => {
  calls = [];
  asleep = "no";
  hold = false;
  held = null;
  vi.stubEnv("NEXT_PUBLIC_API_URL", "http://localhost:8001");
  vi.stubGlobal("fetch", fakeFetch);
});
afterEach(() => {
  cleanup();
  vi.useRealTimers();
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
  vi.unstubAllEnvs();
});

const input = () => screen.getByLabelText<HTMLTextAreaElement>("Your question about the reports");
const isOff = () => button().disabled || button().getAttribute("aria-disabled") === "true";
const waitLine = () => screen.queryByTestId("wait");
const spoken = () => document.getElementById("question-wait")?.textContent;
const button = () => screen.getByRole<HTMLButtonElement>("button", { name: "Ask" });
const result = () => screen.getByRole("region", { name: "Result" });
const statusText = () => within(result()).getByRole("status").textContent;

async function openPage() {
  render(<QuestionPage />);
  await vi.waitFor(() => expect(button().disabled).toBe(false));
  await screen.findAllByRole("link"); // the list of reports
}

async function askFor(question: Scenario) {
  await openPage();
  fireEvent.change(input(), { target: { value: question } });
  fireEvent.click(button());
  await vi.waitFor(() => expect(button().disabled).toBe(false));
}

// ---------------------------------------------------------------- waking up

test("a sleeping backend: waking up, no question possible, then ready", async () => {
  vi.useFakeTimers();
  asleep = "refuses";
  render(<QuestionPage />);
  expect(screen.getByText("Connecting to the backend…")).toBeTruthy();
  await act(() => vi.advanceTimersByTimeAsync(SHOW_WAKING_AFTER_MS));
  expect(screen.getByText(/The backend is waking up/)).toBeTruthy();
  fireEvent.change(input(), { target: { value: "typed while waiting" } });
  fireEvent.submit(input()); // not even around the disabled button
  expect(button().disabled).toBe(true);
  expect(asks()).toEqual([]);

  asleep = "no";
  await act(() => vi.advanceTimersByTimeAsync(PING_AGAIN_AFTER_MS));
  expect(screen.queryByText(/waking up/)).toBeNull();
  expect(button().disabled).toBe(false);
  expect(input().value).toBe("typed while waiting");
  const count = pings().length;
  await act(() => vi.advanceTimersByTimeAsync(60_000));
  expect(pings().length).toBe(count); // no more pings
});

test("waking up may take longer than 60 seconds; after 3 minutes the user decides", async () => {
  vi.useFakeTimers();
  const timeout = vi.spyOn(AbortSignal, "timeout");
  asleep = "hangs";
  render(<QuestionPage />);
  await act(() => vi.advanceTimersByTimeAsync(120_000));
  expect(screen.getByText(/The backend is waking up/)).toBeTruthy();
  expect(pings().length).toBe(1); // one call that waits, not many
  expect(timeout).not.toHaveBeenCalled(); // the 60 seconds are not for the wake-up

  await act(() => vi.advanceTimersByTimeAsync(GIVE_UP_AFTER_MS - 120_000));
  expect(screen.getByText(/The backend does not answer/)).toBeTruthy();
  asleep = "no";
  fireEvent.click(screen.getByRole("button", { name: "Connect again" }));
  await act(() => vi.advanceTimersByTimeAsync(0));
  expect(button().disabled).toBe(false);
});

// ---------------------------------------------------------------- the form

test("typing sends nothing; one click sends one question; the button waits", async () => {
  const user = userEvent.setup();
  hold = true;
  await openPage();
  const before = calls.length;
  await user.type(input(), "Why did it crash?");
  expect(calls.length).toBe(before);

  await user.click(button());
  expect(button().disabled).toBe(true);
  expect(statusText()).toContain("Searching the reports");
  await user.click(button());
  fireEvent.submit(input());
  expect(asks()).toEqual([
    { endpoint: "POST /v1/ask", body: '{"question":"Why did it crash?"}' },
  ]);

  act(() => held?.());
  await vi.waitFor(() => expect(button().disabled).toBe(false));
  expect(asks().length).toBe(1);
});

test("the keyboard is enough, and the focus comes back to the button", async () => {
  const user = userEvent.setup();
  hold = true;
  await openPage();
  await user.tab();
  expect(document.activeElement).toBe(input());
  await user.keyboard("good");
  await user.tab();
  expect(document.activeElement).toBe(button());
  await user.keyboard("{Enter}");
  // Chrome takes the focus from a disabled button. jsdom does not, and ignores blur() on it.
  const waiting = button();
  expect(waiting.disabled).toBe(true);
  waiting.disabled = false;
  waiting.blur();
  waiting.disabled = true;
  expect(document.activeElement).toBe(document.body);
  act(() => held?.());
  await vi.waitFor(() => expect(statusText()).toContain("2 statements"));
  expect(document.activeElement).toBe(button());
  await user.tab();
  expect(document.activeElement?.textContent).toContain("Open the NTSB report");
});

test("an empty or too long question is not sent, and the field says why", async () => {
  await openPage();
  fireEvent.change(input(), { target: { value: "  \n" } });
  fireEvent.click(button());
  expect(screen.getByRole("alert").textContent).toBe("Please type a question.");
  expect(document.activeElement).toBe(input());

  fireEvent.change(input(), { target: { value: "x".repeat(501) } });
  fireEvent.click(button());
  expect(screen.getByRole("alert").textContent).toContain("The limit is 500 characters");
  expect(input().getAttribute("aria-invalid")).toBe("true");
  expect(asks()).toEqual([]);

  // 500 signs that JavaScript counts as 1000, but the backend as 500.
  fireEvent.change(input(), { target: { value: "🛩".repeat(500) } });
  expect(input().getAttribute("aria-invalid")).toBe("false");
  fireEvent.click(button());
  await vi.waitFor(() => expect(asks().length).toBe(1));
});

test("every part has a name for screen readers", async () => {
  await openPage();
  const described = input().getAttribute("aria-describedby")?.split(" ") ?? [];
  expect(described.length).toBe(3);
  for (const id of described) expect(document.getElementById(id)).not.toBeNull();
  expect(result()).toBeTruthy();
  expect(within(result()).getByRole("status")).toBeTruthy(); // there before any result
});

test("the privacy notice next to the question says what happens to it (D-036)", async () => {
  await openPage();
  expect(document.getElementById("question-privacy")?.textContent).toBe(
    "Your question is sent to Google's Gemini API, and Google may use it to improve its " +
      "products. This app does not log your question. Do not type personal or confidential " +
      "information.",
  );
});

// ---------------------------------------------------------------- answers

test("a good answer: each statement with quote, title, section, page and link", async () => {
  await askFor("good");
  const items = within(result()).getAllByRole("listitem");
  expect(items.length).toBe(2);
  const expected = [
    ["The invented airplane ran out of fuel.", "The invented airplane had 12 gallons of fuel at departure.", "Factual Information", "page 3"],
    ["The pilot was not hurt.", "The invented pilot was not injured.", "Injuries", "page 7"],
  ];
  items.forEach((item, i) => {
    const report = DOCUMENTS.documents[i];
    for (const text of expected[i] ?? []) expect(item.textContent).toContain(text);
    expect(item.textContent).toContain(report?.title);
    expect(within(item).getByRole("link").getAttribute("href")).toBe(report?.ntsb_url);
  });
});

test("no link when the report is not in the list, or the list has a wrong link", async () => {
  const real = DOCUMENTS.documents;
  DOCUMENTS.documents = real.map((d, i) =>
    i === 0 ? { ...d, id: "other" } : { ...d, ntsb_url: "https://evil.example/2/pdf" },
  );
  try {
    await askFor("good");
    expect(within(result()).getAllByRole("listitem").length).toBe(2);
    expect(within(result()).queryAllByRole("link")).toEqual([]);
    expect(document.body.innerText ?? "").not.toContain("evil.example");
    expect(document.querySelector('a[href*="evil"]')).toBeNull();
  } finally {
    DOCUMENTS.documents = real;
  }
});

test("HTML, scripts, Markdown and file names appear letter by letter", async () => {
  await askFor("hostile");
  const text = result().textContent;
  for (const hostile of Object.values(HOSTILE)) expect(text).toContain(hostile);
  // Nothing of it became an element.
  expect(result().querySelectorAll("script, img, svg, b, i, strong, em, code").length).toBe(0);
  expect(within(result()).getAllByRole("link").map((a) => a.getAttribute("href"))).toEqual([
    DOCUMENTS.documents[0]?.ntsb_url,
  ]);
  expect(document.title).not.toBe("HACKED");
});

test("the visitor's own question appears letter by letter too", async () => {
  await openPage();
  fireEvent.change(input(), { target: { value: HOSTILE.quote } });
  fireEvent.click(button());
  await vi.waitFor(() => expect(statusText()).toContain("Answer"));
  expect(result().textContent).toContain(HOSTILE.quote);
  expect(result().querySelector("script, img")).toBeNull();
});

// ---------------------------------------------------------------- no answer

test.each<[Scenario, string, string]>([
  ["model_refused", "I don't know", "did not find the answer"],
  ["invalid_citation", "The answer could not be verified", "not match it to an exact quote"],
  ["blocked_question", "Question blocked by a safety rule", "contains instructions"],
  ["blocked_answer", "Answer blocked by a safety rule", "did not pass a safety check"],
  ["413", "The question is too long", "at most 500 characters"],
  ["422", "Please check your question", "1 to 500 characters"],
  ["429 minute", "Too many questions in one minute", "This question was not answered"],
  ["429 day", "You have reached your question limit for today", "The limit is per visitor."],
  ["429 demo", "The demo has reached its question limit for today", "All visitors share this limit"],
  ["503", "Not available right now", "busy or down. Your question was not answered."],
])("%s", async (scenario, title, text) => {
  await askFor(scenario);
  expect(within(result()).getByRole("heading", { level: 2 }).textContent).toBe(title);
  expect(statusText()).toContain(text);
  expect(within(result()).queryAllByRole("listitem")).toEqual([]);
  expect(asks().length).toBe(1); // no retry
  expect(input().value).toBe(scenario); // the question is still there
});

// Red means that something broke. Everything else is a normal result.
const isRed = () => document.querySelector('[class*="-red-"]') !== null;

test.each<Scenario>([
  "good", "model_refused", "invalid_citation", "blocked_question", "blocked_answer", "413", "422",
  "429 minute", "429 day", "429 demo", "503",
])("%s is not red", async (scenario) => {
  await askFor(scenario);
  expect(isRed()).toBe(false);
});

// ---------------------------------------------------------------- the wait after a 429

const seconds = (n: number) => act(() => vi.advanceTimersByTimeAsync(n * 1000));

/** Asks with fake timers, so that a test can jump forward in time. */
async function askWithClock(question: Scenario) {
  vi.useFakeTimers();
  render(<QuestionPage />);
  await seconds(0);
  fireEvent.change(input(), { target: { value: question } });
  fireEvent.click(button());
  await seconds(0);
}

/** The part of the wait line that counts seconds, and the one for less motion. */
const waitParts = () => [...(waitLine()?.children ?? [])].map((part) => part.textContent);

test("own limit per minute: a live countdown, and nothing can be sent before 0", async () => {
  await askWithClock("429 minute");
  expect(waitParts()).toEqual([
    "You can ask again in 42 s.",
    "You can ask again in 1 minute.",
  ]);
  await seconds(1);
  expect(waitParts()[0]).toBe("You can ask again in 41 s.");
  await seconds(40);
  expect(waitParts()[0]).toBe("You can ask again in 1 s.");
  expect(isOff()).toBe(true);
  fireEvent.click(button());
  fireEvent.submit(input());
  await seconds(0);
  expect(asks().length).toBe(1);

  await seconds(1);
  expect(waitParts()[0]).toBe("You can ask again now.");
  expect(isOff()).toBe(false);
  await seconds(24 * 3600);
  expect(asks().length).toBe(1); // the end of the wait sends nothing
});

test("own limit per day: a live countdown with hours", async () => {
  await askWithClock("429 day");
  await seconds(2);
  expect(waitParts()).toEqual(["You can ask again in 4 h 59 min 58 s.", "You can ask again in 5 hours."]);
  // The same time in the message, and it moves with the countdown.
  expect(result().textContent).toContain("It starts again in about 5 hours (midnight UTC).");
  await seconds(3600);
  expect(waitParts()[0]).toContain("3 h 59 min 58 s");
  expect(result().textContent).toContain("It starts again in about 4 hours (midnight UTC).");
  await seconds(17_997 - 3600);
  expect(isOff()).toBe(true);
  await seconds(1);
  expect(isOff()).toBe(false);
});

test("limit of the demo: no seconds, the button waits, and a link to the examples", async () => {
  await askWithClock("429 demo");
  const seen = new Set<string | null | undefined>();
  for (let i = 0; i < 120; i++) {
    seen.add(waitLine()?.textContent);
    await seconds(1);
  }
  expect([...seen]).toEqual(["You can ask again in 5 hours."]);
  expect(isOff()).toBe(true);
  expect(statusText()).toContain("see the recorded examples below");
  const link = within(result()).getByRole("link", { name: "Go to the recorded examples" });
  expect(link.getAttribute("href")).toBe("#examples");
  await seconds(18_000 - 120);
  expect(isOff()).toBe(false);
});

test("a screen reader does not hear every second", async () => {
  await askWithClock("429 minute");
  const heard: (string | null | undefined)[] = [];
  const resultText = statusText();
  for (let i = 0; i <= 45; i++) {
    if (heard.at(-1) !== spoken()) heard.push(spoken());
    expect(statusText()).toBe(resultText); // the other live region stays silent
    await seconds(1);
  }
  expect(heard).toEqual([
    "You can ask again in 42 seconds.",
    "You can ask again in 10 seconds.",
    "You can ask again now.",
  ]);
  // The line that changes every second is hidden from it, and in no live region.
  expect(waitLine()?.getAttribute("aria-hidden")).toBe("true");
  expect(waitLine()?.closest("[role=status], [role=alert], [aria-live]")).toBeNull();
});

test("the server decides: still 429 after the wait gives the new message, and no loop", async () => {
  await askWithClock("429 minute");
  await seconds(42);
  expect(asks().length).toBe(1);
  fireEvent.change(input(), { target: { value: "429 day" } });
  fireEvent.click(button());
  expect(waitLine()).toBeNull(); // no old wait next to a new question
  await seconds(0);
  expect(within(result()).getByRole("heading").textContent).toBe(
    "You have reached your question limit for today",
  );
  expect(waitParts()[0]).toBe("You can ask again in 5 h 00 min 00 s.");
  expect(isOff()).toBe(true);
  await seconds(2 * 18_000);
  expect(asks().length).toBe(2); // two clicks, two questions
});

test("the clock counts, not the ticks: a sleeping tab is right again at its next tick", async () => {
  await askWithClock("429 day");
  vi.setSystemTime(Date.now() + 18_000_000);
  await seconds(1);
  expect(isOff()).toBe(false);
});

test("a good answer after the wait removes the wait line", async () => {
  await askWithClock("429 minute");
  await seconds(42);
  fireEvent.change(input(), { target: { value: "good" } });
  fireEvent.click(button());
  await seconds(0);
  expect(statusText()).toContain("2 statements");
  expect(waitLine()).toBeNull();
  expect(spoken()).toBe("");
});

test("a 429 without Retry-After and a 503 do not block the button", async () => {
  const { headers } = SCENARIOS["429 minute"];
  const retryAfter = headers["Retry-After"] ?? "";
  delete headers["Retry-After"];
  try {
    await askFor("429 minute");
    expect(waitLine()).toBeNull();
    expect(isOff()).toBe(false);
  } finally {
    headers["Retry-After"] = retryAfter;
  }
  cleanup();
  await askFor("503");
  expect(waitLine()).toBeNull();
  expect(isOff()).toBe(false);
});

test("a question stops after 60 seconds, once", async () => {
  const real = AbortSignal.timeout.bind(AbortSignal);
  const timeout = vi.spyOn(AbortSignal, "timeout").mockImplementation(() => real(5));
  await askFor("timeout");
  expect(timeout.mock.calls).toEqual([[60_000]]);
  expect(statusText()).toContain("The answer took too long");
  expect(isRed()).toBe(true);
  expect(asks().length).toBe(1);
});

test("no connection during a question", async () => {
  await openPage();
  asleep = "refuses";
  fireEvent.change(input(), { target: { value: "good" } });
  fireEvent.click(button());
  await vi.waitFor(() => expect(statusText()).toContain("No connection to the backend"));
  expect(isRed()).toBe(true);
  expect(asks().length).toBe(1);
});

test("every scenario of the fake backend has a test here", () => {
  expect(Object.keys(SCENARIOS).sort()).toEqual(
    [
      "good", "hostile", "timeout", "model_refused", "invalid_citation", "blocked_question",
      "blocked_answer", "413", "422", "429 minute", "429 day", "429 demo", "503",
    ].sort(),
  );
});
