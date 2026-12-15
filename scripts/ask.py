"""Ask questions through the real answer() pipeline and print answers, citations
and the refusal counts (D-029). A manual smoke test, NOT an evaluation (Phase 6).

    cd backend && uv run python ../scripts/ask.py "Why did N97HA lose control?"
    cd backend && uv run python ../scripts/ask.py --questions-file ../eval/ann_check/questions.csv \
        --pick 1,3,5,8,10,13,15,22,25,30
    ... --dry-run     preflight only: sends NOTHING (no embedding, no answer request)

SPENDS FREE QUOTA, and asks first:
- embedding: 1 text per question whose vector is not in the disk cache;
- answer model: 1 request per question whose prompt is not in the answer cache,
  0 for a refusal before the model (no_chunks, low_evidence);
- rerank (D-032, on by default; --no-rerank turns it off): 1 request per question
  whose rerank prompt is not in data/cache/rerank.sqlite. One attempt, as in the
  product; a failed rerank falls back to the vector top k and the answer still comes.
When every question vector is cached, the preflight retrieves offline and counts
the answer requests EXACTLY; otherwise the count is an upper bound. The
answer-request cap is that number + 3 (retry slack: a failed call is retried and
every attempt counts toward the cap), or --max-requests; the run never sends
more than the cap. The embedding cap is exactly the uncached count. Both numbers
are printed before anything is sent; a rerun of the same questions costs 0.

Exit codes: 0 = every question answered or refused; 1 = an error;
2 = cancelled or stopped (cap, daily budget, provider unavailable).
The API key is never printed.
"""

from __future__ import annotations

import argparse
import collections
import csv
import json
import sys
from dataclasses import asdict
from pathlib import Path

import psycopg

from app.config import get_settings
from app.embedding.base import Embedder, EmbeddingError
from app.embedding.budget import DailyBudget
from app.embedding.cache import CachedEmbedder, EmbeddingCache, text_hash
from app.embedding.gemini import GeminiEmbedder
from app.generation.answer import (
    DEFAULT_RERANK,
    DEFAULT_STRATEGY,
    AnswerResult,
    answer_from_retrieval,
    check_question,
    log_record,
    rerank_log,
)
from app.generation.cache import DEFAULT_RERANK_CACHE, AnswerCache, CachedAnswerModel
from app.generation.factory import PRODUCT_RERANK_ATTEMPTS
from app.generation.gemini import GeminiAnswerModel, answer_budget
from app.generation.model import ModelError, ModelUnavailable
from app.generation.prompt import build_prompt
from app.ingestion.store import Conn
from app.retrieval.rerank import (
    POOL,
    RERANK_MAX_OUTPUT_TOKENS,
    RERANK_SCHEMA_VERSION,
    RERANK_TIMEOUT_S,
    build_rerank_prompt,
    rerank_retrieval,
)
from app.retrieval.service import RetrievalResult, retrieve

EXIT_OK, EXIT_FAILED, EXIT_STOPPED = 0, 1, 2
RETRY_SLACK = 3  # extra answer requests for retries (429, 5xx, timeouts), D-029


def answer_cap(needed: int, override: int | None) -> int:
    """The hard cap on answer requests: --max-requests, else needed + retry slack."""
    if override is not None:
        return override
    return needed + RETRY_SLACK if needed else 0


def collapsed_reports(conn: Conn, result: AnswerResult) -> dict[str, int]:
    """Which report each collapsed chunk came from (collapse is same-report only)."""
    ids = list(result.retrieval.collapsed)
    if not ids:
        return {}
    rows = conn.execute(
        "SELECT d.accident_number FROM chunks c JOIN documents d ON d.id = c.document_id"
        " WHERE c.id = ANY(%s)",
        (ids,),
    ).fetchall()
    return dict(collections.Counter(str(r[0]) for r in rows))


def load_questions(args: argparse.Namespace) -> list[tuple[str, list[str]]]:
    """(question, expected accident numbers). --pick uses 1-based row numbers."""
    if not args.questions_file:
        return [(q, []) for q in args.questions]
    with args.questions_file.open(newline="", encoding="utf-8") as f:
        rows = [
            (r["question"], [n for n in r["expected"].split(";") if n]) for r in csv.DictReader(f)
        ]
    if args.pick:
        picks = [int(p) for p in args.pick.split(",")]
        bad = [p for p in picks if not 1 <= p <= len(rows)]
        if bad:
            raise SystemExit(f"--pick out of range 1..{len(rows)}: {bad}")
        rows = [rows[p - 1] for p in picks]
    return rows


def show(
    n: int,
    result: AnswerResult,
    expected: list[str],
    collapsed: dict[str, int],
) -> None:
    print(f"\n=== Q{n}: {result.question}")
    top = f"{result.top_similarity:.3f}" if result.top_similarity is not None else "-"
    where = ", ".join(f"{k} x{v}" for k, v in sorted(collapsed.items()))
    print(
        f"    top cosine {top}; collapsed {sum(collapsed.values())}"
        f"{f' ({where})' if where else ''}; model {result.model}; "
        f"cached {result.cached}; tokens {result.tokens_in}/{result.tokens_out}; "
        f"finish {result.finish_reason}"
    )
    if result.refused:
        print(f"    REFUSED: {result.refusal_reason}")
        if result.output_error:
            print(f"      parser: {result.output_error}")
        for f in result.quote_failures:
            where = f" (found in {', '.join(f.found_in)})" if f.found_in else ""
            print(
                f"      bad quote {f.source} {f.problem}, fuzzy {f.fuzzy_ratio}{where}: {f.quote!r}"
            )
    else:
        print(f"    ANSWER: {result.answer}")
        for c in result.citations:
            print(f"      [{c.n}] {c.accident_number} p.{c.page} ({c.section}): {c.quote!r}")
    if expected:
        cited = sorted({c.accident_number or "" for c in result.citations})
        hit = bool(set(cited) & set(expected))
        print(f"    expected {';'.join(expected)}; cited {cited or '-'}; overlap: {hit}")
    else:
        print("    expected: none (off-topic)")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("questions", nargs="*")
    parser.add_argument("--questions-file", type=Path)
    parser.add_argument("--pick", help="row numbers of the questions file, e.g. 1,3,30")
    parser.add_argument("--strategy", choices=["vector", "hybrid"], default=DEFAULT_STRATEGY)
    parser.add_argument("--config", choices=["small", "large"], default="small")
    parser.add_argument("--k", type=int, default=10)
    parser.add_argument("--no-collapse", action="store_true")
    parser.add_argument(
        "--no-rerank",
        dest="rerank",
        action="store_false",
        default=DEFAULT_RERANK,
        help="answer from the vector top k (D-032 reranks the vector top 50 by default)",
    )
    parser.add_argument("--model", help="override ANSWER_MODEL")
    parser.add_argument(
        "--max-requests",
        type=int,
        default=None,
        help=f"answer-request cap (default: requests needed + {RETRY_SLACK} retry slack)",
    )
    parser.add_argument("--dry-run", action="store_true", help="preflight only, send nothing")
    parser.add_argument("--yes", action="store_true", help="do not ask before spending")
    parser.add_argument("--out", type=Path, help="write one JSON log record per question")
    args = parser.parse_args()
    questions = [(check_question(q), e) for q, e in load_questions(args)]
    if not questions:
        parser.error("give questions or --questions-file")

    settings = get_settings()
    key = settings.gemini_api_key
    model_id = args.model or settings.answer_model
    if key is None or not key.get_secret_value().strip():
        print("GEMINI_API_KEY is not set (put it in backend/.env).")
        return EXIT_FAILED
    if not model_id:
        print("No answer model: set ANSWER_MODEL in backend/.env or pass --model.")
        return EXIT_FAILED

    emb_cache, ans_cache, rr_cache = (
        EmbeddingCache(),
        AnswerCache(),
        AnswerCache(DEFAULT_RERANK_CACHE),
    )
    emb_budget = DailyBudget(settings.embedding_ledger_path)
    ans_budget = answer_budget(settings.answer_ledger_path, settings.answer_daily_request_budget)
    probe_embedder = GeminiEmbedder(key, max_requests_per_run=0, budget=DailyBudget(None))
    hashes = [text_hash(q) for q, _ in questions]
    have = emb_cache.get_many(
        probe_embedder.model, probe_embedder.dimensions, "RETRIEVAL_QUERY", hashes
    )
    texts_needed = len({h for h in hashes if h not in have})
    collapse = not args.no_collapse

    def retriever(cap: int) -> tuple[Embedder, GeminiEmbedder]:
        raw = GeminiEmbedder(key, max_requests_per_run=cap, budget=emb_budget)
        return Embedder(CachedEmbedder(raw, emb_cache)), raw

    answer_raw = GeminiAnswerModel(
        key,
        model=model_id,
        budget=ans_budget,
        max_requests_per_run=0,
        schema_field=settings.answer_schema_field,
    )
    model = CachedAnswerModel(answer_raw, ans_cache, answer_raw.settings_key())
    rerank_raw = GeminiAnswerModel(
        key,
        model=model_id,
        budget=ans_budget,
        max_requests_per_run=0,
        schema_field=settings.answer_schema_field,
        max_output_tokens=RERANK_MAX_OUTPUT_TOKENS,
        timeout=RERANK_TIMEOUT_S,
        max_attempts=PRODUCT_RERANK_ATTEMPTS,
    )
    rr_model = CachedAnswerModel(
        rerank_raw, rr_cache, rerank_raw.settings_key(), RERANK_SCHEMA_VERSION
    )
    depth = max(POOL, args.k) if args.rerank else args.k
    code = EXIT_OK
    try:
        with psycopg.connect(settings.database_url, autocommit=True) as conn:
            retrievals: list[RetrievalResult] | None = None
            if texts_needed == 0:  # offline preflight: exact answer-request count
                embedder, _ = retriever(0)
                retrievals = [
                    retrieve(
                        conn,
                        embedder,
                        q,
                        args.strategy,
                        config=args.config,
                        k=depth,
                        collapse=collapse,
                    )
                    for q, _ in questions
                ]
                needed = rr_needed = 0
                for r in retrievals:
                    if not r.chunks:
                        continue
                    if args.rerank:
                        rp = build_rerank_prompt(r.question, r.chunks)
                        if rr_cache.get(rr_model.key(rp.system, rp.user)) is None:
                            rr_needed += 1
                            needed += 1  # its top k is unknown until the call
                            continue
                        r, _ = rerank_retrieval(rr_model, r.question, r, top=args.k)
                    p = build_prompt(r.question, r.chunks)
                    needed += ans_cache.get(model.key(p.system, p.user)) is None
                rr_model.hits = 0
                exact = "exactly" if rr_needed == 0 else "at most"
            else:
                needed, exact = len(questions), "at most"
                rr_needed = len(questions) if args.rerank else 0
            cap = answer_cap(needed, args.max_requests)
            rr_cap = rr_needed  # one attempt per rerank call: no retry slack
            if args.max_requests is not None:
                why = " (--max-requests)"
            elif needed:
                why = f" ({needed} + {RETRY_SLACK} retry slack)"
            else:
                why = ""
            print(
                f"{len(questions)} question(s), model {model_id}, {args.strategy}/{args.config}, "
                f"k={args.k}, collapse={collapse}, rerank={args.rerank}"
                f"{f' (pool {depth})' if args.rerank else ''}.\n"
                f"Embedding texts to send: {texts_needed} (today {emb_budget.used_today()} of "
                f"{emb_budget.limit} used).\n"
                f"Rerank requests needed: {'at most ' if texts_needed else ''}{rr_needed}; "
                f"rerank cap: {rr_cap} (1 attempt each; a failure falls back).\n"
                f"Answer requests needed: {exact} {needed}; request cap: {cap}{why}"
                f" (today {ans_budget.used_today()} of {ans_budget.limit} used; "
                f"quota day {ans_budget.quota_day()}, Pacific)."
            )
            if args.dry_run:
                print("Dry run: nothing was sent.")
                return EXIT_OK
            spend = texts_needed + cap + rr_cap
            if spend and not args.yes:
                prompt = (
                    f"Type 'yes' to send up to {texts_needed} text(s) and "
                    f"{cap + rr_cap} request(s): "
                )
                if input(prompt).strip() != "yes":
                    print("Cancelled. Nothing was sent.")
                    return EXIT_STOPPED
            embedder, emb_raw = retriever(texts_needed)
            answer_raw.max_requests_per_run = cap
            rerank_raw.max_requests_per_run = rr_cap
            reasons: collections.Counter[str] = collections.Counter()
            out = args.out.open("w", encoding="utf-8") if args.out else None
            try:
                for n, (q, expected) in enumerate(questions, 1):
                    r = (
                        retrievals[n - 1]
                        if retrievals
                        else retrieve(
                            conn,
                            embedder,
                            q,
                            args.strategy,
                            config=args.config,
                            k=depth,
                            collapse=collapse,
                        )
                    )
                    before = len(answer_raw.failed_attempts)
                    outcome = None
                    if args.rerank:
                        r, outcome = rerank_retrieval(rr_model, q, r, top=args.k)
                        if outcome.fallback:
                            print(f"    Q{n} rerank fell back to vector order: {outcome.fallback}")
                    try:
                        result = answer_from_retrieval(
                            q, r, model, min_similarity=settings.refusal_min_similarity
                        )
                        result.rerank = outcome
                    finally:
                        for f in answer_raw.failed_attempts[before:]:
                            wait = (
                                f"retry in {f.delay_s:.1f}s" if f.delay_s is not None else "gave up"
                            )
                            print(f"    Q{n} failed attempt {f.attempt}: {f.cause} ({wait})")
                    failed = answer_raw.failed_attempts[before:]
                    collapsed = collapsed_reports(conn, result)
                    show(n, result, expected, collapsed)
                    reasons[result.refusal_reason or "answered"] += 1
                    if out:
                        record = log_record(result)
                        record["collapsed_reports"] = collapsed
                        record["rerank"] = rerank_log(outcome)
                        record["failed_attempts"] = [asdict(f) for f in failed]
                        out.write(json.dumps(record) + "\n")
            except (ModelUnavailable, EmbeddingError) as exc:
                print(f"\nStopped: {exc}")
                code = EXIT_STOPPED
            except ModelError as exc:
                print(f"\nFailed: {exc}")
                code = EXIT_FAILED
            finally:
                if out:
                    out.close()
            done = sum(reasons.values())
            refused = done - reasons["answered"]
            print(
                f"\nDone {done} of {len(questions)}: "
                + ", ".join(f"{k} {v}" for k, v in sorted(reasons.items()))
            )
            if done:
                print(f"Refusal rate: {refused}/{done} = {refused / done:.0%}")
            print(
                f"Failed answer attempts (each counted toward the cap): "
                f"{len(answer_raw.failed_attempts)}\n"
                f"Sent: {emb_raw.texts_sent} embedding text(s), {answer_raw.requests_sent} answer "
                f"request(s), {rerank_raw.requests_sent} rerank request(s); answer cache hits "
                f"{model.hits}, misses {model.misses}; rerank failed attempts "
                f"{len(rerank_raw.failed_attempts)} (each one fell back to vector order).\n"
                f"Budgets today: embedding {emb_budget.used_today()} of {emb_budget.limit} texts, "
                f"answers {ans_budget.used_today()} of {ans_budget.limit} requests."
            )
            return code
    finally:
        emb_cache.close()
        ans_cache.close()
        rr_cache.close()
        emb_budget.close()
        ans_budget.close()


if __name__ == "__main__":
    sys.exit(main())
