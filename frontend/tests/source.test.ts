/** A plain text search of our source, independent of ESLint, and the supply chain rules. */
import { readdirSync, readFileSync } from "node:fs";
import { join } from "node:path";
import { expect, test } from "vitest";

const read = (path: string) => readFileSync(path, "utf8");
const isCode = (path: string) => /\.(tsx?|jsx?|mjs|cjs|css|html|svg)$/.test(path);
const SKIP = new Set(["node_modules", ".next", "out", "next-env.d.ts"]);

function files(dir: string): string[] {
  return readdirSync(dir, { withFileTypes: true })
    .filter((entry) => !SKIP.has(entry.name))
    .flatMap((e) => (e.isDirectory() ? files(join(dir, e.name)) : [join(dir, e.name)]));
}

// Only these files may name the forbidden words: the rules and their tests.
const RULES = ["eslint.config.mjs", "tests/lint-rules.test.ts", "tests/source.test.ts"];
const code = files(".").filter((path) => isCode(path) && !RULES.includes(path));
const FORBIDDEN =
  /dangerouslySetInnerHTML|innerHTML|outerHTML|insertAdjacentHTML|srcdoc|document\.write|\beval\b|new Function|eslint-disable/i;

test("the search sees the source and finds a forbidden word", () => {
  expect(code).toContain("src/app/page.tsx");
  expect(code).toContain("src/api/client.ts");
  expect("<p dangerouslySetInnerHTML={x} />").toMatch(FORBIDDEN);
  expect("window.eval(x)").toMatch(FORBIDDEN);
});

test("no raw HTML, no eval, no switched-off rule", () => {
  expect(code.filter((path) => FORBIDDEN.test(read(path)))).toEqual([]);
});

test("the hydration warning is off for <body> only", () => {
  const uses = files("src").filter((path) => read(path).includes("suppressHydrationWarning"));
  expect(uses).toEqual(["src/app/layout.tsx"]);
  expect(read("src/app/layout.tsx")).toMatch(/<body [^>]*suppressHydrationWarning>/);
  expect(read("src/app/layout.tsx").match(/suppressHydrationWarning/g)?.length).toBe(1);
});

test("the only settings are NEXT_PUBLIC_API_URL and NEXT_PUBLIC_LIVE", () => {
  const src = files("src").concat("next.config.ts").map(read).join("\n");
  const names = [...src.matchAll(/process\.env(\S{0,40})/g)].map((m) => m[1]);
  expect(names.length).toBeGreaterThan(0);
  for (const name of names) expect(name).toMatch(/^\.NEXT_PUBLIC_(API_URL|LIVE)\b/);
});

test("the browser calls the API directly: no server code and no proxy", () => {
  const config = read("next.config.ts");
  expect(config).toContain('output: "export"');
  expect(config).not.toMatch(/rewrites|redirects/);
  const server = /(^|\/)(route|middleware|proxy)\.[jt]sx?$|(^|\/)pages\/api\//;
  expect(files("src").filter((path) => server.test(path) || /["']use server["']/.test(read(path)))).toEqual([]);
});

test("Cloudflare gets the files in out/ and nothing else", () => {
  // Every key, exactly: a script, a binding, a variable or a route would need a new look.
  const config = JSON.parse(read("wrangler.jsonc").replace(/(^|\s)\/\/.*$/gm, "")) as object;
  expect(config).toEqual({
    name: "ntsb-report-qa",
    compatibility_date: expect.stringMatching(/^\d{4}-\d\d-\d\d$/) as string,
    workers_dev: true,
    preview_urls: false,
    assets: { directory: "./out", not_found_handling: "404-page", html_handling: "auto-trailing-slash" },
  });
});

test("the page never uses the fake backend", () => {
  const users = files("src").concat("next.config.ts");
  expect(users.filter((path) => /fake/i.test(read(path)))).toEqual([]);
});

test("exact versions, a pinned Node, and no install scripts", () => {
  type Package = { engines: { node: string } } & Record<
    "dependencies" | "devDependencies",
    Record<string, string>
  >;
  const pkg = JSON.parse(read("package.json")) as Package;
  for (const version of Object.values({ ...pkg.dependencies, ...pkg.devDependencies })) {
    expect(version).toMatch(/^\d+\.\d+\.\d+$/);
  }
  expect(pkg.engines.node).toBe(read(".nvmrc").trim());
  expect(process.versions.node).toBe(pkg.engines.node);
  expect(read(".npmrc")).toMatch(/^ignore-scripts=true$/m);
});

test("every direct dependency is explained in the README", () => {
  const pkg = JSON.parse(read("package.json")) as Record<string, Record<string, string>>;
  const readme = read("README.md");
  for (const name of Object.keys({ ...pkg.dependencies, ...pkg.devDependencies })) {
    expect(readme).toContain(`| \`${name}\` |`);
  }
});
