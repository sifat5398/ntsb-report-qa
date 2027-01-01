/**
 * The fake backend as a server on another origin, for trying the page by hand:
 *
 *   npm run fake                 answers at once
 *   npm run fake -- --wake=15    sleeps for 15 seconds first, like a free host
 *
 * Only this computer can reach it. No model, no database.
 */
import { createServer } from "node:http";
import { parseArgs } from "node:util";

import { reply, SCENARIOS } from "./replies.ts";

const { values } = parseArgs({
  options: {
    wake: { type: "string", default: "0" },
    delay: { type: "string", default: "1.5" }, // seconds before an answer, to see "loading"
    port: { type: "string", default: "8001" },
    page: { type: "string", default: "http://localhost:3000" }, // the only origin it allows
  },
});
const PAGE = values.page;
const awakeAt = Date.now() + Number(values.wake) * 1000;

const server = createServer((request, response) => {
  const chunks: Buffer[] = [];
  request.on("data", (chunk: Buffer) => chunks.push(chunk));
  request.on("end", () => {
    const method = request.method ?? "";
    // The same CORS headers as the real API (backend/app/api/cors.py).
    if (request.headers.origin === PAGE) response.setHeader("Access-Control-Allow-Origin", PAGE);
    response.setHeader("Access-Control-Expose-Headers", "Retry-After, X-Request-ID");
    response.setHeader("Vary", "Origin");

    const isAsk = method === "POST";
    const sleep = Math.max(0, awakeAt - Date.now()) + (isAsk ? Number(values.delay) * 1000 : 0);
    setTimeout(() => {
      if (method === "OPTIONS") {
        response.setHeader("Access-Control-Allow-Methods", "GET, POST");
        response.setHeader("Access-Control-Allow-Headers", "Content-Type");
        response.end();
        return;
      }
      const answer = reply(method, request.url ?? "", Buffer.concat(chunks).toString("utf8"));
      console.log(`${method} ${request.url ?? ""} -> ${answer?.status ?? "no reply"}`);
      if (answer === null) return; // the page must stop waiting by itself
      response.writeHead(answer.status, { "Content-Type": "application/json", ...answer.headers });
      response.end(JSON.stringify(answer.body));
    }, sleep);
  });
});

server.listen(Number(values.port), "localhost", () => {
  console.log(`Fake backend on http://localhost:${values.port}. Type one of these as the question:`);
  console.log(`  ${Object.keys(SCENARIOS).join("\n  ")}`);
  console.log("Any other question gets the good answer.");
});
