"""Embed the 70 golden questions (dev and test) as RETRIEVAL_QUERY vectors (D-030).

    cd backend && uv run python ../scripts/embed_golden.py --dry-run
    cd backend && uv run python ../scripts/embed_golden.py            # asks before sending
    cd backend && uv run python ../scripts/embed_golden.py --yes --max-requests 63
    cd backend && uv run python ../scripts/embed_golden.py --set 6b --dry-run

--set 6b: the Phase 6b dev questions only (eval/golden/dev_6b.jsonl, D-030b), read
through tuning_questions(); the test split is not opened.

Only the disk cache (data/cache/embeddings.sqlite) is written. SPENDS 1 text (1 HTTP
call) per question text not yet cached. --dry-run sends nothing and needs no key.
Request cap: --max-requests, else new texts + 3 retry slack (the same rule as ask.py);
retries count toward it. The daily text budget (900, data/cache/usage.sqlite, D-025)
is the hard limit: a call that would pass it is refused before it is sent.
Prints counts only: no vectors, no scores.

Exit codes: 0 = done, all cached; 1 = error, or fewer than all cached after the run;
2 = stopped (cancelled, request cap, daily budget or quota). Progress is always saved.
"""

from __future__ import annotations

import argparse
import sys

from app.config import get_settings
from app.embedding.base import (
    DailyQuotaExceeded,
    Embedder,
    EmbeddingError,
    RequestBudgetExceeded,
)
from app.embedding.budget import DailyBudget
from app.embedding.cache import CachedEmbedder, EmbeddingCache
from app.embedding.gemini import DEFAULT_DIMENSIONS, DEFAULT_MODEL, GeminiEmbedder
from app.evaluation.embed_golden import (
    RETRY_SLACK,
    TASK_TYPE,
    count_cached,
    default_cap,
    embed_all,
    unique_new_texts,
)
from app.evaluation.golden import (
    DEV_6B_PATH,
    GoldenFormatError,
    GoldenQuestion,
    final_questions,
    tuning_questions,
)

EXIT_OK, EXIT_FAILED, EXIT_STOPPED = 0, 1, 2


def print_table(questions: list[GoldenQuestion], cache: EmbeddingCache) -> None:
    rows = count_cached(questions, cache, DEFAULT_MODEL, DEFAULT_DIMENSIONS)
    print(f"{DEFAULT_MODEL}@{DEFAULT_DIMENSIONS}, task type {TASK_TYPE}")
    print(f"{'split':<7}{'questions':>10}{'cached':>8}{'new':>6}")
    for r in rows:
        print(f"{r.split:<7}{r.questions:>10}{r.cached:>8}{r.new:>6}")
    total_q, total_c = sum(r.questions for r in rows), sum(r.cached for r in rows)
    print(f"{'total':<7}{total_q:>10}{total_c:>8}{total_q - total_c:>6}")


def load_questions(which: str) -> list[GoldenQuestion]:
    """golden: dev via the tuning loader, test only if it is the frozen file (D-030).
    6b: the extra dev questions only (D-030b); the test split is not opened."""
    if which == "6b":
        return tuning_questions(DEV_6B_PATH)
    return [*tuning_questions(), *final_questions()]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--dry-run", action="store_true", help="send nothing; print the plan")
    parser.add_argument(
        "--max-requests",
        type=int,
        default=None,
        help=f"HTTP-call cap (default: new texts + {RETRY_SLACK} retry slack)",
    )
    parser.add_argument("--yes", action="store_true", help="do not ask before sending")
    parser.add_argument("--set", choices=("golden", "6b"), default="golden", dest="which")
    args = parser.parse_args(argv)  # fmt: skip

    try:
        questions = load_questions(args.which)
    except (OSError, GoldenFormatError) as exc:
        print(f"Cannot read the golden set: {exc}", file=sys.stderr)
        return EXIT_FAILED

    settings = get_settings()
    cache = EmbeddingCache()
    budget = DailyBudget(settings.embedding_ledger_path)
    try:
        print_table(questions, cache)
        new = unique_new_texts(questions, cache, DEFAULT_MODEL, DEFAULT_DIMENSIONS)
        cap = default_cap(new) if args.max_requests is None else args.max_requests
        why = "--max-requests" if args.max_requests is not None else f"{new} + {RETRY_SLACK}"
        used, left = budget.used_today(), budget.remaining()
        print(f"Texts to send: {new} (1 text per HTTP call). Request cap: {cap} ({why}).")
        print(
            f"Ledger: {used} of {budget.limit} texts used today, {left} left "
            f"(quota day {budget.quota_day()}, Pacific; "
            f"resets {budget.resets_at():%Y-%m-%d %H:%M %Z})."
        )
        if new > left:
            print(f"Not enough budget today: {new} needed, {left} left. The run would stop early.")
        if args.dry_run:
            print("Dry run: nothing sent.")
            return EXIT_OK
        if new == 0:
            print("Nothing to send.")
            return EXIT_OK

        key = settings.gemini_api_key
        if key is None or not key.get_secret_value().strip():
            print("GEMINI_API_KEY is not set.", file=sys.stderr)
            return EXIT_FAILED
        if not args.yes:
            answer = input(f"Type 'yes' to send up to {min(cap, new)} text(s): ").strip()
            if answer != "yes":
                print("Cancelled: nothing sent.")
                return EXIT_STOPPED

        gemini = GeminiEmbedder(key, max_requests_per_run=cap, budget=budget)
        raw = CachedEmbedder(gemini, cache)
        code, stop = EXIT_OK, ""
        try:
            embed_all(questions, Embedder(raw))
        except (RequestBudgetExceeded, DailyQuotaExceeded) as exc:  # incl. our daily budget
            code, stop = EXIT_STOPPED, f"STOPPED: {exc}"
        except EmbeddingError as exc:
            code, stop = EXIT_FAILED, f"FAILED: {exc}"

        counts = count_cached(questions, cache, DEFAULT_MODEL, DEFAULT_DIMENSIONS)
        cached_now = sum(r.cached for r in counts)
        print()
        if stop:
            print(stop)
        print(f"HTTP calls made: {gemini.requests_sent}")
        print(f"Texts sent: {gemini.texts_sent}")
        print(f"Failed attempts: {len(gemini.failures)}")
        for cause in gemini.failures:
            print(f"  - {cause}")
        print(f"Cache hits {raw.hits}, misses {raw.misses}")
        print(
            f"Ledger: {budget.used_today()} of {budget.limit} used today, {budget.remaining()} left"
        )
        print(f"{TASK_TYPE} vectors cached for the {len(questions)} golden questions: {cached_now}")
        if code == EXIT_OK and cached_now != len(questions):
            print(f"FAILED: expected {len(questions)} cached, found {cached_now}.")
            code = EXIT_FAILED
        return code
    finally:
        cache.close()
        budget.close()


if __name__ == "__main__":
    raise SystemExit(main())
