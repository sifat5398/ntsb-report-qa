import { expect, test } from "vitest";

import { checkApiUrl } from "../src/config";
import { isNtsbLink } from "../src/ntsb";

test.each(["https://api.example.com", "http://localhost:8000", "http://127.0.0.1:8000"])(
  "%s is a valid API address",
  (url) => expect(checkApiUrl(url)).toBe(url),
);

test.each([
  undefined,
  "",
  "/api",
  "api.example.com",
  "http://api.example.com",
  "https://api.example.com/",
  "https://user:password@api.example.com",
  "java" + "script:alert(1)",
])("%s is refused", (url) => expect(() => checkApiUrl(url)).toThrow("NEXT_PUBLIC_API_URL"));

test("only links to data.ntsb.gov", () => {
  expect(isNtsbLink("https://data.ntsb.gov/carol-repgen/api/76733/pdf")).toBe(true);
  for (const bad of [
    "http://data.ntsb.gov/x",
    "https://data.ntsb.gov.evil.example/x",
    "https://data.ntsb.gov@evil.example/x",
    "java" + "script:alert(1)//https://data.ntsb.gov/x",
  ]) {
    expect(isNtsbLink(bad)).toBe(false);
  }
});
