/** Serves the files in out/ like a static host. Only this computer can reach it. */
import { readdirSync, readFileSync, statSync } from "node:fs";
import { createServer } from "node:http";
import { extname, join } from "node:path";

import { isLive } from "../src/config.ts";
import { API, PAGE } from "./addresses.ts";

const TYPES: Record<string, string> = {
  ".html": "text/html; charset=utf-8",
  ".js": "text/javascript; charset=utf-8",
  ".css": "text/css; charset=utf-8",
  ".txt": "text/plain; charset=utf-8",
};

// All files are read once, so a request can only ever get one of these.
const files = new Map(
  readdirSync("out", { recursive: true, encoding: "utf8" })
    .filter((path) => statSync(join("out", path)).isFile())
    .map((path) => [`/${path}`, readFileSync(join("out", path))]),
);
// A live build with another address could call the real backend.
if (isLive() && ![...files].some(([path, file]) => path.endsWith(".js") && file.includes(API))) {
  throw new Error(`out/ is not built for the tests (${API}). Run: npm run build:e2e`);
}

createServer((request, response) => {
  const { pathname } = new URL(request.url ?? "/", PAGE);
  const path = pathname.endsWith("/") ? `${pathname}index.html` : pathname;
  const file = files.get(path);
  response.writeHead(file ? 200 : 404, {
    "Content-Type": TYPES[file ? extname(path) : ".html"] ?? "application/octet-stream",
  });
  response.end(file ?? files.get("/404.html"));
}).listen(Number(new URL(PAGE).port), "localhost");
