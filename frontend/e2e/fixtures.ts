/** What every end-to-end test gets: the fake backend, and a guard on everything the page does. */
import { test as base, expect, type Page } from "@playwright/test";
import { spawn, type ChildProcess } from "node:child_process";
import { once } from "node:events";

import type { Scenario } from "../fake-backend/replies";
import { API, PAGE } from "./addresses";

export class FakeBackend {
  private process: ChildProcess | null = null;

  async start({ wake = 0, delay = 0 } = {}) {
    const port = new URL(API).port;
    const server = spawn(process.execPath, [
      "fake-backend/server.ts", `--port=${port}`, `--page=${PAGE}`, `--wake=${wake}`, `--delay=${delay}`,
    ]);
    this.process = server;
    await new Promise<void>((resolve, reject) => {
      server.stdout.once("data", () => resolve());
      server.once("exit", () => reject(new Error(`the fake backend did not start (port ${port})`)));
    });
    server.stdout.resume(); // nobody reads it: do not let it fill up
  }

  async stop() {
    const server = this.process;
    this.process = null;
    if (server === null || server.exitCode !== null) return;
    const ended = once(server, "exit");
    server.kill();
    await ended;
  }
}

/** Everything the browser asked for, and everything that went wrong in the page. */
export class Traffic {
  requests: string[] = [];
  foreign: string[] = []; // to any address but our page and, in live mode, the fake backend
  errors: string[] = [];
  private known: string[];

  constructor(known: string[]) {
    this.known = known;
  }

  add(method: string, address: string) {
    const url = new URL(address);
    if (url.protocol === "data:" || url.protocol === "blob:") return; // inside the browser
    const known = this.known.includes(url.origin);
    (known ? this.requests : this.foreign).push(`${method} ${known ? url.pathname : address}`);
  }

  asks() {
    return this.requests.filter((request) => request === "POST /v1/ask").length;
  }

  toBackend() {
    return this.requests.filter((request) => / \/(v1\/|healthz)/.test(request)).length;
  }
}

type Fixtures = { allowed: string[]; backend: FakeBackend; traffic: Traffic };

export const test = base.extend<Fixtures>({
  allowed: [[PAGE, API], { option: true }],

  // Off until a test starts it.
  backend: async ({}, provide) => {
    const backend = new FakeBackend();
    await provide(backend);
    await backend.stop();
  },

  // For every test, also those that do not name it.
  traffic: [
    async ({ context, allowed }, provide) => {
      const traffic = new Traffic(allowed);
      context.on("request", (request) => traffic.add(request.method(), request.url()));
      context.on("weberror", (error) => traffic.errors.push(String(error.error())));
      context.on("dialog", (dialog) => {
        traffic.errors.push(`dialog: ${dialog.message()}`);
        void dialog.dismiss();
      });
      context.on("page", (page) =>
        page.on("websocket", (socket) => traffic.add("WEBSOCKET", socket.url())),
      );
      // Never let such a request out, even though the test fails anyway.
      await context.route(
        (url) => !allowed.includes(url.origin),
        (route) => route.abort(),
      );
      await provide(traffic);
      expect(traffic.foreign, "requests to other addresses").toEqual([]);
      expect(traffic.errors, "errors in the page").toEqual([]);
    },
    { auto: true },
  ],
});

export { expect };

// ---------------------------------------------------------------- the parts of the page

export const input = (page: Page) => page.getByLabel("Your question about the reports");
export const button = (page: Page) => page.getByRole("button", { name: "Ask" });
export const result = (page: Page) => page.getByRole("region", { name: "Result" });
export const title = (page: Page) => result(page).getByRole("heading", { level: 2 });
export const examples = (page: Page) => page.getByRole("region", { name: "Recorded examples" });
export const waitLine = (page: Page) => page.getByTestId("wait");

/** Opens the page and waits until the backend is awake and the list of reports is there. */
export async function openPage(page: Page) {
  await page.goto("/");
  await expect(button(page)).toBeEnabled();
  await expect(page.getByRole("region", { name: "The reports" }).getByRole("link")).toHaveCount(2);
}

export async function ask(page: Page, question: Scenario) {
  await input(page).fill(question);
  await button(page).click();
}

/**
 * Lets the page live on for some minutes and fails if it calls the backend by itself. Needs
 * page.clock. In steps with a short real pause, because a call needs real time to end, and
 * only then does the page decide about the next one.
 */
export async function expectSilence(page: Page, traffic: Traffic) {
  const before = traffic.toBackend();
  for (let step = 0; step < 5; step++) {
    await page.clock.runFor(60_000);
    await page.waitForTimeout(50);
  }
  expect(traffic.toBackend(), "calls that nobody asked for").toBe(before);
}
