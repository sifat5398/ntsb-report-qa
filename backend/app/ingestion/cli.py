"""Command line: ingest report files into the database (DECISIONS.md D-023).

    cd backend && uv run python -m app.ingestion.cli ../data/raw/samples --dry-run
    make ingest ARGS="../data/raw/samples"

Exit codes: 0 = done, every chunk embedded; 1 = a file failed or embedding
failed; 2 = stopped by the request cap or the daily quota (run again later).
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
from app.embedding.base import (
    DailyQuotaExceeded,
    Embedder,
    EmbeddingError,
    RawEmbedder,
    RequestBudgetExceeded,
    model_id,
)
from app.embedding.cache import DEFAULT_CACHE_PATH, CachedEmbedder, EmbeddingCache
from app.embedding.gemini import GeminiEmbedder
from app.ingestion.parser import ParseError
from app.ingestion.pipeline import (
    MEASURED_CHARS_PER_TOKEN,
    Estimate,
    embed_all,
    embed_inputs,
    estimate,
    find_files,
    pending_inputs,
    prepare_file,
    save_files,
)
from app.ingestion.store import DEFAULT_BATCH_SIZE, Conn, EmbedInputMode, coverage

EXIT_OK, EXIT_FAILED, EXIT_STOPPED = 0, 1, 2
RawFactory = Callable[[int], RawEmbedder]  # max_requests_per_run -> raw embedder


def gemini_factory(max_requests: int) -> RawEmbedder:
    key = get_settings().gemini_api_key
    if key is None or not key.get_secret_value().strip():
        raise EmbeddingError("GEMINI_API_KEY is not set (put it in backend/.env).")
    return GeminiEmbedder(key, max_requests_per_run=max_requests)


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
    return parser.parse_args(argv)


def describe(est: Estimate, max_requests: int) -> str:
    lines = [
        f"  chunk inputs to embed: {est.texts} ({est.unique} unique, {est.cached} already cached)",
        f"  characters to send: {est.chars:,}",
        f"  HTTP requests: {est.requests} (1 batch call = 1 request, measured D-020)",
        f"  tokens: ~{est.tokens_measured:,} at {MEASURED_CHARS_PER_TOKEN} chars/token (measured) "
        f"(limiter assumes {est.tokens_limiter:,})",
        f"  time: at least {est.minutes_at_limit:.1f} min (limiter: 25K estimated tokens/min)",
    ]
    if est.requests > max_requests:
        lines.append(
            f"  NOTE: the request cap is {max_requests}; this run stops after it. Run again."
        )
    return "\n".join(lines)


def dry_run(files: list[Path], mode: EmbedInputMode, cache: EmbeddingCache, batch_size: int) -> int:
    texts: list[str] = []
    failed = 0
    for path in files:
        try:
            prepared = prepare_file(path, path.read_bytes())
        except (ParseError, OSError) as exc:
            failed += 1
            print(f"{path.name}: FAILED, {exc}")
            continue
        counts = ", ".join(f"{n} {len(c)}" for n, c in prepared.chunks.items())
        print(f"{path.name}: {prepared.doc.page_count} pages, chunks: {counts}")
        texts += embed_inputs(prepared, mode)
    print(f"\nDRY RUN (no database writes, no API calls), embed input = {mode}:")
    print(describe(estimate(texts, cache, batch_size=batch_size), max_requests=10**9))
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
) -> int:
    args = parse_args(argv)
    mode = cast(EmbedInputMode, args.embed_input)
    files = find_files(args.paths)
    if not files:
        print("No .pdf, .md or .txt files found.")
        return EXIT_FAILED
    cache = EmbeddingCache(cache_path)
    try:
        if args.dry_run:
            return dry_run(files, mode, cache, args.batch_size)
        url = database_url or get_settings().database_url
        with psycopg.connect(url, autocommit=True) as conn:
            print(f"Saving {len(files)} file(s):")
            summary = save_files(conn, files)
            print(
                f"Saved: {summary.new} new, {summary.existing} already ingested, "
                f"{len(summary.failed)} failed, {summary.chunks_saved} chunks."
            )
            code = EXIT_FAILED if summary.failed else EXIT_OK
            if args.no_embed:
                return code
            embed_code = embed_step(conn, args, mode, cache, raw_factory, ask)
            return max(code, embed_code)
    finally:
        cache.close()


def embed_step(
    conn: Conn,
    args: argparse.Namespace,
    mode: EmbedInputMode,
    cache: EmbeddingCache,
    raw_factory: RawFactory,
    ask: Callable[[str], str],
) -> int:
    try:
        raw = raw_factory(args.max_requests)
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
    print(describe(est, args.max_requests))
    needs_ok = est.requests > 0 and not args.yes
    if needs_ok and ask("Type 'yes' to spend this quota: ").strip() != "yes":
        print("Cancelled. Chunks are saved; nothing was sent.")
        return EXIT_STOPPED

    def sent() -> int:
        return int(getattr(raw, "requests_sent", 0))

    code = EXIT_OK
    try:
        embed_all(conn, embedder, mode, batch_size=args.batch_size, requests_sent=sent)
    except (RequestBudgetExceeded, DailyQuotaExceeded) as exc:
        print(f"Stopped: {exc}")
        code = EXIT_STOPPED
    except EmbeddingError as exc:
        print(f"Embedding failed: {exc}. Finished batches are saved; run again to resume.")
        code = EXIT_FAILED
    except KeyboardInterrupt:
        print("Interrupted. Finished batches are saved; run again to resume.")
        code = EXIT_STOPPED
    print(f"HTTP requests sent: {sent()}; cache hits: {cached.hits}, misses: {cached.misses}")
    report(conn, embedder.model_id, mode)
    return code


def report(conn: Conn, model: str, mode: EmbedInputMode) -> None:
    for config, (done, total) in coverage(conn, model, mode).items():
        print(f"  {config}: {done}/{total} chunks embedded with {model} + {mode}")
    rows = conn.execute("SELECT status, count(*) FROM documents GROUP BY 1 ORDER BY 1").fetchall()
    print("  documents: " + ", ".join(f"{s} {n}" for s, n in rows))


if __name__ == "__main__":
    sys.exit(main())
