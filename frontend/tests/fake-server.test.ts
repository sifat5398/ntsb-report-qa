/** The fake backend as a real server: it starts, sleeps, and has the real API's CORS rules. */
import { spawn, type ChildProcess } from "node:child_process";
import { afterAll, beforeAll, expect, test } from "vitest";

import { MARKER, SCENARIOS } from "../fake-backend/replies";

const URL = "http://localhost:18001";
const PAGE = { Origin: "http://localhost:3000" };
let server: ChildProcess;

beforeAll(async () => {
  server = spawn(process.execPath, [
    "fake-backend/server.ts", "--port=18001", "--delay=0", "--wake=0.5",
  ]);
  await new Promise<void>((resolve, reject) => {
    server.stdout?.once("data", () => resolve());
    server.once("exit", () => reject(new Error("the fake backend did not start")));
  });
});
afterAll(() => void server.kill());

const ask = (question: string, headers: Record<string, string> = PAGE) =>
  fetch(`${URL}/v1/ask`, { method: "POST", headers, body: JSON.stringify({ question }) });

test("it sleeps first, then answers", async () => {
  const start = performance.now();
  expect(await (await fetch(`${URL}/healthz`)).json()).toEqual({ status: "ok", version: MARKER });
  expect(performance.now() - start).toBeGreaterThan(200);
});

test("a 429 has a Retry-After that a page on another origin may read", async () => {
  const response = await ask("429 minute");
  expect(response.status).toBe(429);
  expect(response.headers.get("Retry-After")).toBe("42");
  expect(response.headers.get("Access-Control-Allow-Origin")).toBe(PAGE.Origin);
  expect(response.headers.get("Access-Control-Expose-Headers")).toContain("Retry-After");
  const other = await ask("429 minute", { Origin: "https://evil.example" });
  expect(other.headers.get("Access-Control-Allow-Origin")).toBeNull();
});

test("every scenario gives its status", async () => {
  for (const [name, scenario] of Object.entries(SCENARIOS)) {
    if (scenario !== null) expect((await ask(name)).status, name).toBe(scenario.status);
  }
});
