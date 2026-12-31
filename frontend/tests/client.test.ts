import { afterEach, beforeEach, expect, test, vi } from "vitest";

import { ask, health, listDocuments } from "../src/api/client";

const API = "http://localhost:8000";
const fetchMock = vi.fn<typeof fetch>();

beforeEach(() => {
  vi.stubEnv("NEXT_PUBLIC_API_URL", API);
  vi.stubGlobal("fetch", fetchMock);
});
afterEach(() => {
  vi.unstubAllEnvs();
  vi.unstubAllGlobals();
  fetchMock.mockReset();
});

function reply(status: number, body: string, headers: Record<string, string> = {}) {
  fetchMock.mockResolvedValue(new Response(body, { status, headers }));
}

/** Like the real fetch: no reply, and it stops when the signal says so. */
function neverReplies() {
  fetchMock.mockImplementation(
    (_url, init) =>
      new Promise((_resolve, reject) => {
        init?.signal?.addEventListener("abort", () => reject(new Error("aborted")));
      }),
  );
}

const error = JSON.stringify({ request_id: "r1", error: { code: "rate_limited", message: "Wait." } });

test("each function calls the API directly, without cookies", async () => {
  reply(200, "{}");
  await ask({ question: "Why?" });
  reply(200, '{"documents": []}');
  await listDocuments();
  reply(200, '{"status": "ok"}');
  await health();
  const calls = fetchMock.mock.calls.map(([url, init]) => [url, init?.method, init?.credentials]);
  expect(calls).toEqual([
    [`${API}/v1/ask`, "POST", "omit"],
    [`${API}/v1/documents`, "GET", "omit"],
    [`${API}/healthz`, "GET", "omit"],
  ]);
  const init = fetchMock.mock.calls[0]?.[1];
  expect(init?.body).toBe('{"question":"Why?"}');
  expect(init?.headers).toEqual({ "Content-Type": "application/json" });
});

test("a good reply is returned as data", async () => {
  reply(200, '{"status": "ok", "version": "0.1.0"}');
  expect(await health()).toEqual({ ok: true, data: { status: "ok", version: "0.1.0" } });
});

test("a 429 keeps its message and Retry-After", async () => {
  reply(429, error, { "Retry-After": "42" });
  expect(await ask({ question: "Why?" })).toEqual({
    ok: false,
    failure: {
      kind: "http",
      status: 429,
      code: "rate_limited",
      message: "Wait.",
      requestId: "r1",
      retryAfterSeconds: 42,
    },
  });
});

test("an error without a readable Retry-After has null", async () => {
  reply(503, error);
  expect(await health()).toMatchObject({ failure: { status: 503, retryAfterSeconds: null } });
});

test.each([
  [502, "<html>Bad gateway</html>"],
  [500, '{"detail": "x"}'],
  [500, "null"],
  [200, "<html></html>"],
  [200, "null"],
])("a reply %i %s is not our API", async (status, body) => {
  reply(status, body);
  expect(await health()).toEqual({ ok: false, failure: { kind: "bad_response" } });
});

test("no connection: one call, no retry", async () => {
  fetchMock.mockRejectedValue(new TypeError("Failed to fetch"));
  expect(await ask({ question: "Why?" })).toEqual({ ok: false, failure: { kind: "network" } });
  expect(fetchMock).toHaveBeenCalledTimes(1);
});

test("timeout and cancel are different", async () => {
  neverReplies();
  expect(await ask({ question: "Why?" }, { timeoutMs: 5 })).toEqual({
    ok: false,
    failure: { kind: "timeout" },
  });
  const controller = new AbortController();
  const pending = health({ signal: controller.signal });
  controller.abort();
  expect(await pending).toEqual({ ok: false, failure: { kind: "cancelled" } });
});
