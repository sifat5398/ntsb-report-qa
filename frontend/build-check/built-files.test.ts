/** Checks on the files a visitor downloads. Run `npm run build` first. */
import { readdirSync, readFileSync, statSync } from "node:fs";
import { join } from "node:path";
import { expect, test } from "vitest";

import { DOCUMENTS, HOSTILE, MARKER, reply, SCENARIOS } from "../fake-backend/replies";
import { examples } from "../src/page-data";

// The same shapes as the backend's log filter, and the ones of services we may use later.
const KEYS =
  /AIza[\w-]{6,}|\bAQ\.[\w-]{20,}|gsk_\w{6,}|\borg_[A-Za-z0-9]{6,}|\bsk-[\w-]{16,}|\bsb[ps]?_\w{10,}|\bnpm_\w{20,}|\bgh[pousr]_\w{20,}|\beyJ[\w-]{10,}\.[\w-]{10,}|PRIVATE KEY|postgres(ql)?:\/\/|[a-z]{2,20}:\/\/[^\s/:@"'`]{1,100}:[^\s/@"'`]{1,200}@/;
const SECRET_NAMES = /GEMINI_API_KEY|GROQ_API_KEY|OPENROUTER_API_KEY|DATABASE_URL/;

const files = readdirSync("out", { recursive: true, encoding: "utf8" })
  .map((path) => join("out", path))
  .filter((path) => statSync(path).isFile());
const text = (path: string) => readFileSync(path, "latin1"); // every byte, also in binary files

test("the search finds key shapes", () => {
  for (const fake of [
    "AIza" + "x".repeat(35),
    "AQ." + "x".repeat(30),
    "gsk_" + "x".repeat(40),
    "sk-or-v1-" + "x".repeat(40),
    "postgresql" + "://u:p@host/db",
    "https" + "://user:password@host",
  ]) {
    expect(`a="${fake}"`).toMatch(KEYS);
  }
});

test("the build is a static page with our code in it", () => {
  expect(text("out/index.html")).toContain("NTSB Report Q&amp;A");
  const scripts = files.filter((path) => path.endsWith(".js")).map(text);
  expect(scripts.some((script) => script.includes("/v1/documents"))).toBe(true);
});

test("both pages are complete without JavaScript and without the backend", () => {
  const home = text("out/index.html");
  const how = text("out/how-it-works/index.html");
  expect(home).toContain('id="examples"');
  expect(home).toContain(examples.dont_know.question);
  expect(home).toContain(examples.answer.citations[0]?.ntsb_url);
  expect(how).toContain("What we measured: attacks");
});

test("nothing of the fake backend is in the built files", () => {
  // First: the marker really is in every kind of reply, so searching for it means something.
  const bodies = [reply("GET", "/healthz", ""), reply("GET", "/v1/documents", "")]
    .concat(Object.values(SCENARIOS))
    .filter((r) => r !== null)
    .map((r) => JSON.stringify(r.body));
  expect(bodies.length).toBe(14);
  for (const body of bodies) expect(body).toContain(MARKER);

  const traces = [
    MARKER,
    "fake-backend",
    "HACKED",
    "invented airplane",
    ...Object.values(HOSTILE),
    ...DOCUMENTS.documents.map((d) => d.ntsb_url),
  ];
  expect(files.filter((path) => traces.some((t) => text(path).includes(t)))).toEqual([]);
});

test("no key and no name of a secret in the built files", () => {
  // Only the file and the shape's first characters: a real key must not reach the log.
  const found = files.flatMap((path) => {
    const match = KEYS.exec(text(path)) ?? SECRET_NAMES.exec(text(path));
    return match ? [`${path}: ${match[0].slice(0, 4)}…`] : [];
  });
  expect(found).toEqual([]);
});
