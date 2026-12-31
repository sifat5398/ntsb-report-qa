import { expect, test } from "vitest";

import { failureMessage, refusalMessage, waitText } from "../src/messages";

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
  [null, ""],
  [1, "You can ask again in 1 second."],
  [89, "You can ask again in 89 seconds."],
  [90, "You can ask again in 2 minutes."],
  [5400, "You can ask again in 2 hours."],
])("wait of %s seconds", (seconds, text) => expect(waitText(seconds)).toBe(text));
