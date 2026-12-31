/**
 * Replies of the fake backend, for tests and for trying the page by hand. Never part of the
 * page: a test searches the built files for MARKER, which is in every reply.
 *
 * The types come from the real API, so a reply that does not fit does not compile.
 */
import {
  BLOCKED_ANSWER_TEXT,
  BLOCKED_QUESTION_TEXT,
  MAX_QUESTION_CHARS,
  REFUSAL_TEXT,
  type AskResponse,
  type CitationOut,
  type DocumentsResponse,
  type Endpoints,
  type ErrorBody,
  type RefusalReason,
} from "../src/api/schema.ts";
import { LIMIT_MESSAGES } from "../src/limits.ts";

export const MARKER = "FAKE-BACKEND";

export type Reply = { status: number; headers: Record<string, string>; body: unknown };
export type Scenario = keyof typeof SCENARIOS;

const DOC_1 = "00000000-0000-4000-8000-000000000001";
const DOC_2 = "00000000-0000-4000-8000-000000000002";

export const DOCUMENTS: DocumentsResponse = {
  documents: [
    {
      id: DOC_1,
      accident_number: "FAKE001",
      title: `${MARKER} CESSNA 172, N00001, Sampletown, AK`,
      ntsb_url: `https://data.ntsb.gov/${MARKER}/1/pdf`,
    },
    {
      id: DOC_2,
      accident_number: "FAKE002",
      title: `${MARKER} PIPER PA-28, N00002, Exampleville, TX`,
      ntsb_url: `https://data.ntsb.gov/${MARKER}/2/pdf`,
    },
  ],
};

function citation(n: number, fields: Partial<CitationOut>): CitationOut {
  return {
    n,
    chunk_id: `00000000-0000-4000-8000-00000000010${n}`,
    document_id: DOC_1,
    accident_number: "FAKE001",
    title: `${MARKER} CESSNA 172, N00001, Sampletown, AK`,
    section: "Factual Information",
    page: 3,
    page_start: 3,
    page_end: 3,
    quote: "The invented airplane had 12 gallons of fuel at departure.",
    quote_truncated: false,
    ...fields,
  };
}

function askResponse(fields: Partial<AskResponse>): AskResponse {
  return {
    request_id: `${MARKER}-request`,
    refused: false,
    answer: "",
    refusal_reason: null,
    claims: [],
    citations: [],
    retrieval: {
      strategy: "vector",
      config: "small",
      k: 10,
      collapse: true,
      top_similarity: 0.7,
      chunk_ids: [],
      rerank: null,
    },
    usage: { model: MARKER, cached: false, tokens_in: 1, tokens_out: 1, latency_ms: {} },
    ...fields,
  };
}

const GOOD = askResponse({
  answer: "The invented airplane ran out of fuel. [1] The pilot was not hurt. [2]",
  claims: [
    { text: "The invented airplane ran out of fuel.", citations: [1] },
    { text: "The pilot was not hurt.", citations: [2] },
  ],
  citations: [
    citation(1, {}),
    citation(2, {
      document_id: DOC_2,
      accident_number: "FAKE002",
      title: `${MARKER} PIPER PA-28, N00002, Exampleville, TX`,
      section: "Injuries",
      page: 7,
      quote: "The invented pilot was not injured.",
    }),
  ],
});

/** Text that must appear on the page letter by letter, and never run or be formatted. */
export const HOSTILE = {
  claim: '<b>Bold</b> **stars** [link](https://evil.example) <a href="https://evil.example">x</a>',
  quote:
    '<script>document.title="HACKED"</script><img src=x onerror="document.title=\'HACKED\'"> # Heading',
  title: '../../report <i>final</i>";.pdf.html',
  section: "`code` &lt;b&gt; <svg onload=alert(1)>",
};

const HOSTILE_ANSWER = askResponse({
  answer: HOSTILE.claim,
  claims: [{ text: HOSTILE.claim, citations: [1] }],
  citations: [citation(1, { quote: HOSTILE.quote, title: HOSTILE.title, section: HOSTILE.section })],
});

function ok(body: AskResponse): Reply {
  return { status: 200, headers: {}, body };
}

function refused(reason: RefusalReason, answer: string): Reply {
  return ok(askResponse({ refused: true, refusal_reason: reason, answer }));
}

function error(
  status: Endpoints["POST /v1/ask"]["errorStatus"],
  code: string,
  message: string,
  retryAfter?: number,
): Reply {
  const body: ErrorBody = { request_id: `${MARKER}-request`, error: { code, message } };
  return {
    status,
    headers: retryAfter === undefined ? {} : { "Retry-After": String(retryAfter) },
    body,
  };
}

/** What to type as the question, and the reply. null: no reply ever. */
export const SCENARIOS = {
  good: ok(GOOD),
  hostile: ok(HOSTILE_ANSWER),
  model_refused: refused("model_refused", REFUSAL_TEXT),
  invalid_citation: refused("invalid_citation", REFUSAL_TEXT),
  blocked_question: refused("blocked_question", BLOCKED_QUESTION_TEXT),
  blocked_answer: refused("blocked_answer", BLOCKED_ANSWER_TEXT),
  "413": error(413, "request_too_large", `The request is too large (${MARKER})`),
  "422": error(422, "invalid_request", "question: The question contains control characters"),
  "429 minute": error(429, "rate_limited", LIMIT_MESSAGES.per_minute, 42),
  "429 day": error(429, "rate_limited", LIMIT_MESSAGES.per_day, 18_000),
  "429 demo": error(429, "rate_limited", LIMIT_MESSAGES.per_day_total, 18_000),
  "503": error(
    503,
    "unavailable",
    "The answer model is not available right now. Please try again later.",
    30,
  ),
  timeout: null,
} satisfies Record<string, Reply | null>;

export function reply(method: string, path: string, body: string): Reply | null {
  switch (`${method} ${path}`) {
    case "GET /healthz":
      return { status: 200, headers: {}, body: { status: "ok", version: MARKER } };
    case "GET /v1/documents":
      return { status: 200, headers: {}, body: DOCUMENTS };
    case "POST /v1/ask": {
      const { question } = JSON.parse(body) as { question: string };
      if ([...question].length > MAX_QUESTION_CHARS) return SCENARIOS["422"];
      const name = question.trim().toLowerCase();
      return name in SCENARIOS ? SCENARIOS[name as Scenario] : SCENARIOS.good;
    }
    default:
      return { status: 404, headers: {}, body: { detail: `Not Found (${MARKER})` } };
  }
}
