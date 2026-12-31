import { expect, test } from "vitest";

import { failureMessage, refusalMessage } from "../src/messages";

test.each([
  ["no_chunks", "I don't know"],
  ["low_evidence", "I don't know"],
  ["no_citation", "The answer could not be verified"],
  ["invalid_output", "The answer could not be verified"],
  ["something_new", "No answer"],
  ["toString", "No answer"],
  [null, "No answer"],
])("refusal %s", (reason, title) => expect(refusalMessage(reason).title).toBe(title));

test("an unknown 429 and an unknown error have a general text", () => {
  const http = { kind: "http", code: "x", message: "New text", requestId: "r9" } as const;
  expect(failureMessage({ ...http, status: 429, retryAfterSeconds: null }).title).toBe("Too many questions");
  expect(failureMessage({ ...http, status: 500, retryAfterSeconds: null }).text).toContain("r9");
});

test.each([
  ["question: String should have at least 1 character", "Please check your question"],
  ["question: Field required; k: Input should be a valid integer", "Please check your question"],
  ["Content-Type: must be application/json", "The question was not accepted"],
  ["Invalid request", "The question was not accepted"],
])("422 %s: our own text, never the backend's", (message, title) => {
  const shown = failureMessage({
    kind: "http", code: "invalid_request", requestId: "r9", status: 422, message,
    retryAfterSeconds: null,
  });
  expect(shown.title).toBe(title);
  for (const part of message.split("; ")) expect(shown.text).not.toContain(part);
});
