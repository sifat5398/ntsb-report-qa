"""Ask questions and show the top chunks of vector, keyword and hybrid side by side.

SPENDS FREE QUOTA: 1 HTTP call and 1 text (what Google's daily limit counts) per
question that is not in the disk cache yet (asked questions are cached, so asking
again costs 0). The call cap is set to exactly that number, every text is charged
to the daily budget ledger (D-025), and the script asks before sending.

    cd backend && uv run python ../scripts/search.py "What was the probable cause?" "..."
    cd backend && uv run python ../scripts/search.py --max-requests 0 "..."   # cache only

This is a manual look, NOT an evaluation: it cannot say which strategy is better
(that needs the golden set, Phase 6). Uses the dev database (DATABASE_URL) and
the key in backend/.env, which is never printed.
"""

from __future__ import annotations

import argparse
import sys
import textwrap
from typing import cast

import psycopg

from app.config import get_settings
from app.embedding.base import Embedder, EmbeddingError
from app.embedding.budget import DailyBudget
from app.embedding.cache import CachedEmbedder, EmbeddingCache, text_hash
from app.embedding.gemini import GeminiEmbedder
from app.retrieval.models import ChunkConfig
from app.retrieval.service import STRATEGIES, RetrievedChunk, retrieve
from app.retrieval.vector import VectorIndex


def describe(c: RetrievedChunk | None) -> str:
    if c is None:
        return "(nothing)"
    pages = f"p.{c.page_start}" + (f"-{c.page_end}" if c.page_end != c.page_start else "")
    text = " ".join(c.text.split())[:120]
    sim = f"{c.similarity:.3f}" if c.similarity is not None else "-"
    ranks = f"vec#{c.vector_rank or '-'} kw#{c.keyword_rank or '-'}"
    return (
        f"{c.accident_number or c.title} | {c.section or '(no section)'} | {pages}"
        f" | cos {sim} | {ranks}\n{textwrap.indent(text, ' ' * 14)}"
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("questions", nargs="+")
    parser.add_argument("--config", choices=["small", "large"], default="small")
    parser.add_argument("--k", type=int, default=3)
    parser.add_argument("--index", choices=["auto", "hnsw", "exact"], default="auto")
    parser.add_argument("--max-requests", type=int, default=None, help="default: uncached count")
    parser.add_argument("--yes", action="store_true", help="do not ask before spending")
    args = parser.parse_args()

    settings = get_settings()
    key = settings.gemini_api_key
    if key is None or not key.get_secret_value().strip():
        sys.exit("GEMINI_API_KEY is not set (put it in backend/.env).")
    cache = EmbeddingCache()
    gemini_probe = GeminiEmbedder(key, max_requests_per_run=0, budget=DailyBudget(None))
    hashes = [text_hash(q) for q in args.questions]
    cached = cache.get_many(gemini_probe.model, gemini_probe.dimensions, "RETRIEVAL_QUERY", hashes)
    uncached = len({h for h in hashes if h not in cached})
    cap = uncached if args.max_requests is None else args.max_requests
    print(
        f"{len(args.questions)} question(s): {uncached} need 1 request each, the rest are cached."
    )
    budget = DailyBudget(settings.embedding_ledger_path)
    print(
        f"Request cap for this run: {cap}. Daily budget: {budget.used_today()} of "
        f"{budget.limit} texts used today (quota day {budget.quota_day()}, Pacific)."
    )
    ask = uncached and cap and not args.yes
    if ask and input(f"Type 'yes' to spend up to {cap} request(s): ").strip() != "yes":
        sys.exit("Cancelled. Nothing was sent.")

    gemini = GeminiEmbedder(key, max_requests_per_run=cap, budget=budget)
    raw = CachedEmbedder(gemini, cache)
    embedder = Embedder(raw)
    config = cast(ChunkConfig, args.config)
    index = cast(VectorIndex, args.index)
    try:
        with psycopg.connect(settings.database_url, autocommit=True) as conn:
            for n, question in enumerate(args.questions, 1):
                results = {
                    s: retrieve(conn, embedder, question, s, config=config, k=args.k, index=index)
                    for s in STRATEGIES
                }
                hybrid = results["hybrid"]
                print(f"\n=== Q{n}: {question}")
                print(
                    f"    preset {config}, index {index}, stems {list(hybrid.keyword_stems)},"
                    f" AND-query matches {hybrid.keyword_and_matches}"
                )
                for rank in range(args.k):
                    print(f"  #{rank + 1}")
                    for s in ("vector", "keyword", "hybrid"):
                        chunks = results[s].chunks
                        found = chunks[rank] if rank < len(chunks) else None
                        print(f"    {s:<8}  {describe(found)}")
    except EmbeddingError as exc:
        sys.exit(f"Stopped: {exc}")
    finally:
        cache.close()
    print(
        f"\nHTTP calls sent: {gemini.requests_sent}; texts sent: {gemini.texts_sent}; "
        f"cache hits {raw.hits}, misses {raw.misses}; budget used today: {budget.used_today()}"
    )
    budget.close()


if __name__ == "__main__":
    main()
