"""Command line: ingest report files into the database (DECISIONS.md D-023).

    cd backend && uv run python -m app.ingestion.cli ../data/raw/samples --dry-run
    make ingest ARGS="../data/raw/samples"

Exit codes: 0 = done, every chunk embedded; 1 = a file failed or embedding
failed; 2 = stopped by the request cap, our daily text budget or Google's daily
quota (progress is saved; run again later, after the daily reset for a budget stop).
The API key is never printed: it is only passed to GeminiEmbedder, which
sends it in a header and scrubs it from error messages.
"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import cast

import psycopg

from app.config import get_settings
from app.corpus.manifest import read_manifest
from app.embedding.base import (
    DailyBudgetExceeded,
    DailyQuotaExceeded,
    Embedder,
    EmbeddingError,
    RawEmbedder,
    RequestBudgetExceeded,
    model_id,
)
from app.embedding.budget import GOOGLE_DAILY_TEXT_LIMIT, DailyBudget
from app.embedding.cache import DEFAULT_CACHE_PATH, CachedEmbedder, EmbeddingCache
from app.embedding.gemini import GeminiEmbedder
from app.embedding.ratelimit import DEFAULT_MAX_TEXTS_PER_MIN
from app.guardrails.files import guarded_prepare
from app.ingestion.parser import ParseError
from app.ingestion.pipeline import (
    MEASURED_CHARS_PER_TOKEN,
    Estimate,
    embed_all,
    embed_inputs,
    estimate,
    find_files,
    pending_inputs,
    save_files,
)
from app.ingestion.store import DEFAULT_BATCH_SIZE, Conn, DocumentMeta, EmbedInputMode, coverage

EXIT_OK, EXIT_FAILED, EXIT_STOPPED = 0, 1, 2
RawFactory = Callable[[int, DailyBudget], RawEmbedder]  # (request cap, budget) -> embedder


def gemini_factory(max_requests: int, budget: DailyBudget) -> RawEmbedder:
    key = get_settings().gemini_api_key
    if key is None or not key.get_secret_value().strip():
        raise EmbeddingError("GEMINI_API_KEY is not set (put it in backend/.env).")
    return GeminiEmbedder(key, max_requests_per_run=max_requests, budget=budget)


def parse_args(argv: Sequence[str] | None) -> argparse.Namespace:
    settings = get_settings()
    parser = argparse.ArgumentParser(prog="ingest", description="Ingest report files.")
    parser.add_argument("paths", nargs="+", type=Path, help="files or folders")
    parser.add_argument("--dry-run", action="store_true", help="parse + estimate only")
    parser.add_argument("--no-embed", action="store_true", help="save chunks, do not embed")
    parser.add_argument("--yes", action="store_true", help="do not ask before embedding")
    parser.add_argument("--max-requests", type=int, default=settings.embedding_max_requests_per_run)
    parser.add_argument(
        "--embed-input", choices=["with_context", "text_only"], default=settings.embed_input
    )
    parser.add_argument("--batch-size", type=int, default=DEFAULT_BATCH_SIZE)
    parser.add_argument(
        "--manifest",
        type=Path,
        help="data/corpus/manifest.csv: set title and source_url (never the embedded text)",
    )
    return parser.parse_args(argv)


def describe(est: Estimate, max_requests: int, budget: DailyBudget) -> str:
    used, limit = budget.used_today(), budget.limit
    after = used + est.send
    lines = [
        f"  chunk inputs to embed: {est.texts} ({est.unique} unique, {est.cached} already cached)",
        f"  HTTP calls: {est.requests} (counted separately by Google, not by its limits)",
        f"  TEXTS to send: {est.send} (each counts 1 toward the 1,000/day and 100/min limits)",
        f"  characters to send: {est.chars:,}",
        f"  tokens: ~{est.tokens_measured:,} at {MEASURED_CHARS_PER_TOKEN} chars/token (measured) "
        f"(limiter assumes {est.tokens_limiter:,})",
        f"  time: at least {est.minutes_at_limit:.1f} min (limiter: "
        f"{DEFAULT_MAX_TEXTS_PER_MIN} texts/min and 25K estimated tokens/min)",
        f"  today's budget (quota day {budget.quota_day()}, Pacific time): {used} used + "
        f"{est.send} = {after} of {limit} texts ({after / limit:.0%}; "
        f"Google's limit is {GOOGLE_DAILY_TEXT_LIMIT:,})",
    ]
    if after > limit:
        reset = budget.resets_at().astimezone()
        left = budget.remaining()
        lines.append(
            f"  NOTE: only {left} text{'' if left == 1 else 's'} left today; the run stops "
            f"there with exit code 2. Run again after {reset:%Y-%m-%d %H:%M} (your time) "
            "to continue."
        )
    if est.requests > max_requests:
        lines.append(
            f"  NOTE: the request cap is {max_requests}; this run stops after it. Run again."
        )
    return "\n".join(lines)


def load_metadata(path: Path | None) -> dict[str, DocumentMeta]:
    return {e.accident_number: e for e in read_manifest(path)} if path else {}


def dry_run(
    files: list[Path],
    mode: EmbedInputMode,
    cache: EmbeddingCache,
    batch_size: int,
    budget: DailyBudget,
    metadata: dict[str, DocumentMeta],
) -> int:
    texts: list[str] = []
    failed = 0
    for path in files:
        try:
            prepared = guarded_prepare(path, path.read_bytes(), metadata.get(path.stem.upper()))
        except (ParseError, OSError, ValueError) as exc:
            failed += 1
            print(f"{path.name}: FAILED, {exc}")
            continue
        counts = ", ".join(f"{n} {len(c)}" for n, c in prepared.chunks.items())
        print(f"{path.name}: {prepared.doc.page_count} pages, chunks: {counts}")
        texts += embed_inputs(prepared, mode)
    print(f"\nDRY RUN (no database writes, no API calls), embed input = {mode}:")
    print(describe(estimate(texts, cache, batch_size=batch_size), 10**9, budget))
    print("  (assumes none of these files is in the database yet; the real run orders")
    print("   chunks by document id, so batch boundaries and the request count can differ by 1-2)")
    return EXIT_FAILED if failed else EXIT_OK


def main(
    argv: Sequence[str] | None = None,
    *,
    raw_factory: RawFactory = gemini_factory,
    cache_path: Path = DEFAULT_CACHE_PATH,
    database_url: str | None = None,
    ask: Callable[[str], str] = input,
    budget: DailyBudget | None = None,
) -> int:
    args = parse_args(argv)
    mode = cast(EmbedInputMode, args.embed_input)
    files = find_files(args.paths)
    if not files:
        print("No .pdf, .md or .txt files found.")
        return EXIT_FAILED
    if args.manifest is not None and not args.manifest.is_file():
        print(f"Manifest not found: {args.manifest}")
        return EXIT_FAILED
    metadata = load_metadata(args.manifest)
    cache = EmbeddingCache(cache_path)
    own_budget = budget is None
    budget = budget or DailyBudget(get_settings().embedding_ledger_path)
    try:
        if args.dry_run:
            return dry_run(files, mode, cache, args.batch_size, budget, metadata)
        url = database_url or get_settings().database_url
        with psycopg.connect(url, autocommit=True) as conn:
            print(f"Saving {len(files)} file(s):")
            summary = save_files(conn, files, metadata=metadata, prepare=guarded_prepare)
            print(
                f"Saved: {summary.new} new, {summary.existing} already ingested, "
                f"{len(summary.failed)} failed, {summary.chunks_saved} chunks."
            )
            if summary.metadata_updated:
                print(
                    f"Title and source_url updated: {summary.metadata_updated} "
                    "(nothing re-embedded)"
                )
            code = EXIT_FAILED if summary.failed else EXIT_OK
            if args.no_embed:
                return code
            embed_code = embed_step(conn, args, mode, cache, raw_factory, ask, budget)
            return max(code, embed_code)
    finally:
        cache.close()
        if own_budget:
            budget.close()


def embed_step(
    conn: Conn,
    args: argparse.Namespace,
    mode: EmbedInputMode,
    cache: EmbeddingCache,
    raw_factory: RawFactory,
    ask: Callable[[str], str],
    budget: DailyBudget,
) -> int:
    try:
        raw = raw_factory(args.max_requests, budget)
    except EmbeddingError as exc:
        print(f"Embedding not started: {exc}")
        return EXIT_FAILED
    cached = CachedEmbedder(raw, cache)
    embedder = Embedder(cached)
    texts = pending_inputs(conn, embedder.model_id, mode)
    if not texts:
        print("Nothing to embed: every chunk is already embedded with this model and mode.")
        report(conn, embedder.model_id, mode)
        return EXIT_OK
    est = estimate(
        texts, cache, model=raw.model, dimensions=raw.dimensions, batch_size=args.batch_size
    )
    print(f"\nEmbedding with {model_id(raw)}, embed input = {mode}:")
    print(describe(est, args.max_requests, budget))
    needs_ok = est.send > 0 and not args.yes
    if needs_ok and ask("Type 'yes' to spend this quota: ").strip() != "yes":
        print("Cancelled. Chunks are saved; nothing was sent.")
        return EXIT_STOPPED

    def sent() -> int:
        return int(getattr(raw, "requests_sent", 0))

    def texts_sent() -> int:
        return int(getattr(raw, "texts_sent", 0))

    code = EXIT_OK
    try:
        embed_all(conn, embedder, mode, batch_size=args.batch_size, requests_sent=sent)
    except DailyBudgetExceeded as exc:
        print(f"Stopped (daily budget): {exc}")
        code = EXIT_STOPPED
    except (RequestBudgetExceeded, DailyQuotaExceeded) as exc:
        print(f"Stopped: {exc}")
        code = EXIT_STOPPED
    except EmbeddingError as exc:
        print(f"Embedding failed: {exc}. Finished batches are saved; run again to resume.")
        code = EXIT_FAILED
    except KeyboardInterrupt:
        print("Interrupted. Finished batches are saved; run again to resume.")
        code = EXIT_STOPPED
    print(
        f"HTTP calls sent: {sent()}; texts sent: {texts_sent()}; "
        f"cache hits: {cached.hits}, misses: {cached.misses}"
    )
    print(f"  today's budget: {budget.used_today()} of {budget.limit} texts used")
    report(conn, embedder.model_id, mode)
    return code


def report(conn: Conn, model: str, mode: EmbedInputMode) -> None:
    for config, (done, total) in coverage(conn, model, mode).items():
        print(f"  {config}: {done}/{total} chunks embedded with {model} + {mode}")
    rows = conn.execute("SELECT status, count(*) FROM documents GROUP BY 1 ORDER BY 1").fetchall()
    print("  documents: " + ", ".join(f"{s} {n}" for s, n in rows))


if __name__ == "__main__":
    sys.exit(main())
