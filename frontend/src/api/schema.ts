// Generated from the backend by `make api-types`. Do not edit.
// A backend test fails when this file and the API differ.

export const MAX_QUESTION_CHARS = 500;
export const REFUSAL_TEXT = "I don't know. The documents do not contain this information.";
export const BLOCKED_QUESTION_TEXT = "I can't answer this, because the question contains instructions for the app. Please ask only about the reports.";
export const BLOCKED_ANSWER_TEXT = "I can't show this answer, because it did not pass a safety check.";
export type RefusalReason = "no_chunks" | "low_evidence" | "invalid_output" | "model_refused" | "no_citation" | "invalid_citation" | "blocked_question" | "blocked_answer";

export type AskRequest = {
  question: string;
  strategy?: "vector" | "hybrid";
  config?: "small" | "large";
  k?: number;
  document_ids?: Array<string> | null;
  collapse?: boolean;
  rerank?: boolean;
};

export type AskResponse = {
  request_id: string;
  refused: boolean;
  answer: string;
  refusal_reason: string | null;
  claims: Array<ClaimOut>;
  citations: Array<CitationOut>;
  retrieval: RetrievalOut;
  usage: UsageOut;
};

export type CitationOut = {
  n: number;
  chunk_id: string;
  document_id: string;
  accident_number: string | null;
  title: string;
  section: string | null;
  page: number;
  page_start: number;
  page_end: number;
  quote: string;
  quote_truncated: boolean;
};

export type ClaimOut = {
  text: string;
  citations: Array<number>;
};

export type DocumentOut = {
  id: string;
  accident_number: string;
  title: string;
  ntsb_url: string;
};

export type DocumentsResponse = {
  documents: Array<DocumentOut>;
};

export type ErrorBody = {
  request_id: string;
  error: ErrorDetail;
};

export type ErrorDetail = {
  code: string;
  message: string;
};

export type RerankOut = {
  applied: boolean;
  fallback: string | null;
  cached: boolean | null;
  latency_ms: number | null;
};

export type RetrievalOut = {
  strategy: string;
  config: string;
  k: number;
  collapse: boolean;
  top_similarity: number | null;
  chunk_ids: Array<string>;
  rerank: RerankOut | null;
};

export type UsageOut = {
  model: string | null;
  cached: boolean;
  tokens_in: number | null;
  tokens_out: number | null;
  latency_ms: Record<string, number>;
};

export type Endpoints = {
  "POST /v1/ask": {
    body: AskRequest;
    ok: AskResponse;
    error: ErrorBody;
    errorStatus: 413 | 422 | 429 | 500 | 503;
  };
  "GET /v1/documents": {
    body: null;
    ok: DocumentsResponse;
    error: ErrorBody;
    errorStatus: 413 | 422 | 429 | 500 | 503;
  };
  "GET /healthz": {
    body: null;
    ok: Record<string, string>;
    error: ErrorBody;
    errorStatus: 413 | 422 | 429 | 500 | 503;
  };
};
