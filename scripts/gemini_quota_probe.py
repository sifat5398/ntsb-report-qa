"""Probe the Gemini embedding API with at most 7 real requests. SPENDS FREE QUOTA.

Question: does one batchEmbedContents call with 5 texts count as 1 request or
as 5 against the 1,000 requests/day limit? Our code can only count what it
SENDS; Google's count is only on the AI Studio usage dashboard. So:

  1. Note "requests today" for gemini-embedding-001 on the dashboard.
  2. Run:   cd backend && uv run python ../scripts/gemini_quota_probe.py
     It sends exactly: 1 batch of 5 texts + 5 single calls (same texts) + 1 query = 7.
  3. When the dashboard updates: "Total requests" +7 (HTTP calls); Rate Limit page
     RPD +11 (texts). See the RESULT below.
  4. Run:   cd backend && uv run python ../scripts/gemini_quota_probe.py --from-cache
     Must print "HTTP requests sent: 0" (request cap 0: it CANNOT spend quota).

RESULT (2026-12-06, D-020): the "Total requests" chart went from 0 to 7, so it
counts HTTP calls. CORRECTED 2026-12-07: the Rate Limit page (RPM / RPD, the
limits that matter) counts every TEXT, so one run of this probe uses 11 of the
1,000 texts/day. Responses contain only `embeddings[].values`; there is no
usageMetadata (no token counts). Run 1 is charged to the daily budget ledger.

Run 1 never reads the cache (otherwise single calls could be cache hits and the
count would be meaningless); it only writes the results to the cache at the end.
The key is read from backend/.env (GEMINI_API_KEY) and is never printed.
Texts come from the committed public-domain fixture, not from the PDFs.
"""

from __future__ import annotations

import argparse
import math
import sys
from pathlib import Path

import httpx

from app.config import get_settings
from app.embedding.base import EmbeddingError, TaskType, Vector, normalize
from app.embedding.budget import DailyBudget
from app.embedding.cache import CachedEmbedder, EmbeddingCache, text_hash
from app.embedding.gemini import GeminiEmbedder
from app.embedding.ratelimit import RateLimiter
from app.ingestion.chunker import SMALL, chunk_pages
from app.ingestion.cleaner import clean_pages
from app.ingestion.models import Page
from app.ingestion.store import NewDocument, build_context, embed_input

FIXTURE = (
    Path(__file__).resolve().parents[1] / "backend/tests/fixtures/text/ANC21LA073_pages_1-2.txt"
)
QUERY = "What was the probable cause of the accident?"
PROBE_REQUEST_CAP = 10  # the owner's limit; the probe needs 7


def probe_texts() -> list[str]:
    raw = FIXTURE.read_text(encoding="utf-8").split("\f")
    pages = clean_pages([Page(i + 1, t) for i, t in enumerate(raw)]).pages
    doc = NewDocument("ANC21LA073", "probe", len(pages), accident_number="ANC21LA073")
    chunks = chunk_pages(pages, SMALL)[:5]
    return [embed_input(build_context(doc, c.section), c.text, "with_context") for c in chunks]


def length(v: Vector) -> float:
    return math.sqrt(sum(x * x for x in v))


def cosine(a: Vector, b: Vector) -> float:
    na, nb = normalize(a), normalize(b)
    return sum(x * y for x, y in zip(na, nb, strict=True))


class Log:
    """httpx event hooks: count every request and show each response's shape."""

    def __init__(self) -> None:
        self.sent = 0

    def on_request(self, request: httpx.Request) -> None:
        self.sent += 1
        n = request.content.count(b'"taskType"')
        print(f"  -> HTTP request #{self.sent}: {request.url.path} ({n} text(s))")

    def on_response(self, response: httpx.Response) -> None:
        response.read()
        try:
            data = response.json()
        except ValueError:
            data = {}
        keys = sorted(data) if isinstance(data, dict) else []
        line = f"  <- HTTP {response.status_code}; response keys: {keys}"
        if isinstance(data, dict):
            embeddings = data.get("embeddings") or []
            if embeddings and isinstance(embeddings[0], dict):
                line += f"; keys per embedding: {sorted(embeddings[0])}"
            if "error" in data:
                line += f"; error status: {data['error'].get('status')}"
        print(line)


def embedder(log: Log, cap: int, budget: DailyBudget) -> GeminiEmbedder:
    key = get_settings().gemini_api_key
    print(f"key present: {'yes' if key and key.get_secret_value().strip() else 'no'}")
    if key is None:
        sys.exit("Put GEMINI_API_KEY in backend/.env first.")
    client = httpx.Client(
        timeout=60.0, event_hooks={"request": [log.on_request], "response": [log.on_response]}
    )
    return GeminiEmbedder(
        key,
        budget=budget,
        max_requests_per_run=cap,
        max_attempts=1,
        client=client,
        limiter=RateLimiter(),
    )


def report(name: str, raw: Vector) -> None:
    print(
        f"  {name}: dims={len(raw)} length before normalize={length(raw):.4f} "
        f"after={length(normalize(raw)):.4f}"
    )


def run_live(cache: EmbeddingCache) -> None:
    texts = probe_texts()
    print(
        f"Run 1 (LIVE, no cache reads). Will send exactly 7 HTTP calls carrying 11 texts. "
        f"Texts: {len(texts)} chunks of {[len(t) for t in texts]} chars + 1 query."
    )
    if input("Type 'yes' to spend 11 of the 1,000 texts/day (7 HTTP calls): ").strip() != "yes":
        sys.exit("Cancelled. Nothing was sent.")
    log = Log()
    gemini = embedder(log, PROBE_REQUEST_CAP, DailyBudget(get_settings().embedding_ledger_path))

    print("\n[1] one batch call with 5 texts (RETRIEVAL_DOCUMENT)")
    batch = gemini.embed_raw(texts, "RETRIEVAL_DOCUMENT")
    for i, v in enumerate(batch):
        report(f"text {i}", v)

    print("\n[2] five single calls, same 5 texts (RETRIEVAL_DOCUMENT)")
    singles = [gemini.embed_raw([t], "RETRIEVAL_DOCUMENT")[0] for t in texts]
    diffs = [
        max(abs(x - y) for x, y in zip(a, b, strict=True))
        for a, b in zip(batch, singles, strict=True)
    ]
    print(f"  max |batch - single| per text: {[f'{d:.2e}' for d in diffs]}")

    print("\n[3] one query call (RETRIEVAL_QUERY)")
    query = gemini.embed_raw([QUERY], "RETRIEVAL_QUERY")[0]
    report("query", query)
    scores = [cosine(query, v) for v in batch]
    print(f"  cosine(query, text i): {[f'{s:.3f}' for s in scores]}")

    save(cache, "RETRIEVAL_DOCUMENT", dict(zip(texts, batch, strict=True)), gemini)
    save(cache, "RETRIEVAL_QUERY", {QUERY: query}, gemini)
    print(
        f"\nHTTP requests sent (counted by our code): {log.sent}  (embedder count: "
        f"{gemini.requests_sent})"
    )
    print(f"Texts sent: {gemini.texts_sent} (what the daily limit counts; expected 11).")


def save(
    cache: EmbeddingCache, task: TaskType, items: dict[str, Vector], g: GeminiEmbedder
) -> None:
    cache.put_many(g.model, g.dimensions, task, {text_hash(t): v for t, v in items.items()})


def run_from_cache(cache: EmbeddingCache) -> None:
    texts = probe_texts()
    print("Run 2 (CACHE ONLY). Request cap is 0: a cache miss stops with an error.")
    log = Log()
    cached = CachedEmbedder(embedder(log, 0, DailyBudget(None)), cache)  # cap 0: cannot send
    try:
        cached.embed_raw(texts, "RETRIEVAL_DOCUMENT")
        cached.embed_raw([QUERY], "RETRIEVAL_QUERY")
    except EmbeddingError as exc:
        sys.exit(f"Cache miss, nothing sent: {exc}")
    print(f"cache hits: {cached.hits}, misses: {cached.misses}")
    print(f"HTTP requests sent: {log.sent}")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--from-cache", action="store_true", help="second run: 0 requests")
    args = parser.parse_args()
    cache = EmbeddingCache()
    try:
        run_from_cache(cache) if args.from_cache else run_live(cache)
    finally:
        cache.close()


if __name__ == "__main__":
    main()
