/**
 * The typed client of our API. The browser calls the API directly (D-035).
 *
 * It never throws and never retries: every outcome is a value that the page must handle.
 * The types come from the backend (schema.ts).
 */
import { apiUrl } from "../config";
import type { AskRequest, Endpoints, ErrorBody } from "./schema";

export const ASK_TIMEOUT_MS = 60_000;

export type Failure =
  | {
      kind: "http"; // the API answered with an error
      status: number;
      code: string;
      message: string;
      requestId: string;
      retryAfterSeconds: number | null;
    }
  | { kind: "timeout" }
  | { kind: "cancelled" } // by our own page, for example when it closes
  | { kind: "network" } // no connection, or a reply that the browser may not read
  | { kind: "bad_response" }; // not our API's format

export type Result<T> = { ok: true; data: T } | { ok: false; failure: Failure };

type Options = { signal?: AbortSignal; timeoutMs?: number };

export function ask(body: AskRequest, options: Options = {}) {
  return call("POST /v1/ask", body, { timeoutMs: ASK_TIMEOUT_MS, ...options });
}

export function listDocuments(options: Options = {}) {
  return call("GET /v1/documents", null, options);
}

/** No timeout by default: a sleeping backend can need long to wake up. */
export function health(options: Options = {}) {
  return call("GET /healthz", null, options);
}

async function call<E extends keyof Endpoints>(
  endpoint: E,
  body: Endpoints[E]["body"],
  { signal, timeoutMs }: Options,
): Promise<Result<Endpoints[E]["ok"]>> {
  const [method, path] = endpoint.split(" ") as [string, string];
  const url = apiUrl() + path;
  const timeout = timeoutMs === undefined ? undefined : AbortSignal.timeout(timeoutMs);
  const signals = [signal, timeout].filter((s) => s !== undefined);

  let response: Response;
  let text: string;
  try {
    response = await fetch(url, {
      method,
      credentials: "omit", // no cookies
      signal: AbortSignal.any(signals),
      ...(body === null
        ? {}
        : { headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) }),
    });
    text = await response.text();
  } catch {
    if (signal?.aborted) return failed({ kind: "cancelled" });
    return failed({ kind: timeout?.aborted ? "timeout" : "network" });
  }

  const data = parse(text);
  if (response.ok && typeof data === "object" && data !== null) {
    // The shape is not checked again here: a backend test keeps schema.ts true.
    return { ok: true, data: data as Endpoints[E]["ok"] };
  }
  if (response.ok || !isErrorBody(data)) return failed({ kind: "bad_response" });
  return failed({
    kind: "http",
    status: response.status,
    code: data.error.code,
    message: data.error.message,
    requestId: data.request_id,
    retryAfterSeconds: seconds(response.headers.get("Retry-After")),
  });
}

function failed(failure: Failure): { ok: false; failure: Failure } {
  return { ok: false, failure };
}

function parse(text: string): unknown {
  try {
    return JSON.parse(text);
  } catch {
    return undefined;
  }
}

/** Checked, because a host in front of the API can send its own error page. */
function isErrorBody(data: unknown): data is ErrorBody {
  const body = data as Partial<ErrorBody> | null | undefined;
  return (
    typeof body?.request_id === "string" &&
    typeof body.error?.code === "string" &&
    typeof body.error.message === "string"
  );
}

function seconds(header: string | null): number | null {
  return header !== null && /^\d+$/.test(header) ? Number(header) : null;
}
