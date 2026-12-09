"""HNSW versus exact vector search (D-024): recall@k, near-ties, EXPLAIN plans, latency.

Two query sets, searched with both paths of app.retrieval.vector.vector_search:
  --set stored     N stored chunk vectors per preset (md5(id) order), the query's
                   own chunk left out of both lists. 0 API calls. Diagnostic only:
                   chunk vectors are not question vectors.
  --set questions  the committed questions file, embedded as RETRIEVAL_QUERY.
                   SPENDS 1 text (1 HTTP call) per question not in the disk cache.
                   The call cap is exactly that number, every text is charged to
                   the daily budget ledger (D-025), and the script asks first.
                   The pass rule (app.retrieval.ann_check.PASS_RULE) applies here.

    cd backend && uv run python ../scripts/ann_vs_exact.py --set stored
    cd backend && uv run python ../scripts/ann_vs_exact.py --set questions
    cd backend && uv run python ../scripts/ann_vs_exact.py --set questions --max-requests 0

EXPLAIN is printed once per preset for each path: exact must show no index,
hnsw must show the preset's HNSW index. Everything goes into
eval/results/ann_vs_exact_<set>[_ef<N>]_<date>.json.
Exit codes: 0 = done; 1 = a plan is not what it must be, or an error;
2 = stopped (cancelled, request cap or daily budget).
"""

from __future__ import annotations

import argparse
import json
import statistics
import subprocess
import sys
import time
from dataclasses import asdict
from datetime import date
from pathlib import Path
from typing import Any
from uuid import UUID

import psycopg

from app.config import get_settings
from app.embedding.base import DailyQuotaExceeded, Embedder, EmbeddingError, Vector
from app.embedding.budget import DailyBudget
from app.embedding.cache import CachedEmbedder, EmbeddingCache, text_hash
from app.embedding.gemini import GeminiEmbedder
from app.ingestion.store import Conn
from app.retrieval.ann_check import (
    NEAR_TIE,
    PASS_RULE,
    Comparison,
    compare,
    explain,
    plan_matches,
    read_questions,
    summarize,
    verdict,
)
from app.retrieval.models import CHUNK_CONFIGS, ChunkConfig
from app.retrieval.vector import VectorIndex, ef_search_for, vector_search

ROOT = Path(__file__).resolve().parents[1]
QUESTIONS = ROOT / "eval" / "ann_check" / "questions.csv"
RESULTS = ROOT / "eval" / "results"
EXIT_OK, EXIT_FAILED, EXIT_STOPPED = 0, 1, 2

# (label, vector, chunk to leave out, expected accident numbers)
Query = tuple[str, Vector, UUID | None, list[str]]


def git_state() -> dict[str, Any]:
    def run(*cmd: str) -> str:
        return subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True).stdout.strip()

    return {
        "commit": run("git", "rev-parse", "HEAD"),
        "dirty": bool(run("git", "status", "-s", "--untracked-files=no")),
    }


def parse_vector(text: str) -> Vector:
    return [float(x) for x in text.strip("[]").split(",")]


def stored_queries(conn: Conn, config: ChunkConfig, n: int) -> list[Query]:
    rows = conn.execute(
        "SELECT c.id, d.accident_number, c.embedding::text FROM chunks c"
        " JOIN documents d ON d.id = c.document_id"
        " WHERE c.chunk_config = %s AND c.embedding IS NOT NULL"
        " ORDER BY md5(c.id::text) LIMIT %s",
        (config, n),
    ).fetchall()
    return [(f"chunk {r[0]}", parse_vector(str(r[2])), r[0], [str(r[1])]) for r in rows]


def embed_questions(args: argparse.Namespace) -> list[Query] | int:
    """Question vectors through the disk cache. Returns an exit code when stopped."""
    questions = read_questions(args.questions)
    settings = get_settings()
    key = settings.gemini_api_key
    if key is None or not key.get_secret_value().strip():
        print("GEMINI_API_KEY is not set (put it in backend/.env).")
        return EXIT_FAILED
    cache = EmbeddingCache()
    probe = GeminiEmbedder(key, max_requests_per_run=0, budget=DailyBudget(None))
    hashes = [text_hash(q.text) for q in questions]
    cached = cache.get_many(probe.model, probe.dimensions, "RETRIEVAL_QUERY", hashes)
    uncached = sum(1 for h in hashes if h not in cached)
    cap = uncached if args.max_requests is None else args.max_requests
    budget = DailyBudget(settings.embedding_ledger_path)
    print(
        f"{len(questions)} questions from {args.questions.name}: {len(cached)} cached, "
        f"{uncached} need 1 text (1 HTTP call) each. Request cap: {cap}.\n"
        f"Daily budget: {budget.used_today()} of {budget.limit} texts used today "
        f"(quota day {budget.quota_day()}, Pacific)."
    )
    if uncached and cap and not args.yes:
        answer = input(f"Type 'yes' to send up to {min(cap, uncached)} text(s): ").strip()
        if answer != "yes":
            print("Cancelled. Nothing was sent.")
            cache.close()
            budget.close()
            return EXIT_STOPPED
    gemini = GeminiEmbedder(key, max_requests_per_run=cap, budget=budget)
    raw = CachedEmbedder(gemini, cache)
    embedder = Embedder(raw)
    queries: list[Query] = []
    try:
        for q in questions:
            queries.append((q.text, embedder.embed_query(q.text), None, list(q.expected)))
    except (DailyQuotaExceeded, EmbeddingError) as exc:
        print(f"Stopped: {exc}")
        return EXIT_STOPPED
    finally:
        print(
            f"HTTP calls sent: {gemini.requests_sent}; texts sent: {gemini.texts_sent}; "
            f"cache hits {raw.hits}, misses {raw.misses}; "
            f"budget used today: {budget.used_today()}"
        )
        cache.close()
        budget.close()
    return queries


def timed(
    conn: Conn,
    query: Query,
    config: ChunkConfig,
    model: str,
    limit: int,
    index: VectorIndex,
    ef_search: int | None,
) -> tuple[list[Any], float]:
    start = time.perf_counter()
    hits = vector_search(
        conn,
        query[1],
        config=config,
        model_id=model,
        limit=limit,
        index=index,
        ef_search=ef_search,
    )
    return hits, (time.perf_counter() - start) * 1000


def run_preset(
    conn: Conn, config: ChunkConfig, queries: list[Query], args: argparse.Namespace
) -> dict[str, Any] | None:
    models = conn.execute(
        "SELECT embedding_model, count(*) FROM chunks"
        " WHERE chunk_config = %s AND embedding IS NOT NULL GROUP BY 1",
        (config,),
    ).fetchall()
    if len(models) != 1:
        print(f"preset {config}: expected one embedding model, found {models}")
        return None
    model, n_chunks = str(models[0][0]), int(models[0][1])
    print(f"\npreset {config}: {n_chunks} embedded chunks ({model}), {len(queries)} queries")

    plans: dict[str, dict[str, Any]] = {}
    for index in ("exact", "hnsw"):
        plan = explain(
            conn,
            queries[0][1],
            config=config,
            model_id=model,
            limit=10,
            index=index,
            ef_search=args.ef_search,
        )
        ok = plan_matches(plan, config, index)
        plans[index] = {"ok": ok, "plan": plan.splitlines()}
        want = "no index" if index == "exact" else f"chunks_embedding_hnsw_{config}"
        print(f"  EXPLAIN {index} (must use {want}): {'OK' if ok else 'WRONG'}")
        print("    " + plan.replace("\n", "\n    "))

    per_k: dict[str, Any] = {}
    per_query: list[dict[str, Any]] = [
        {"query": q[0], "expected": q[3], "recall": {}} for q in queries
    ]
    summaries = []
    for k in args.k:
        limit = k + 1 if queries[0][2] is not None else k
        results: list[Comparison] = []
        ms: dict[str, list[float]] = {"exact": [], "hnsw": []}
        for q, record in zip(queries, per_query, strict=True):
            exact, t_exact = timed(conn, q, config, model, limit, "exact", None)
            hnsw, t_hnsw = timed(conn, q, config, model, limit, "hnsw", args.ef_search)
            ms["exact"].append(t_exact)
            ms["hnsw"].append(t_hnsw)
            result = compare(exact, hnsw, k, exclude=q[2])
            results.append(result)
            record["recall"][str(k)] = asdict(result)
        s = summarize(k, results)
        summaries.append(s)
        per_k[str(k)] = {
            **asdict(s),
            "ef_search": ef_search_for(limit, args.ef_search),
            "median_ms": {i: statistics.median(v) for i, v in ms.items()},
        }
        print(
            f"  k={k:<3} recall mean {s.mean:.4f}, min {s.min:.2f}, queries below 1.0: "
            f"{s.below_one}/{s.queries}, misses {s.misses} (near-ties {s.near_ties})"
            f" | ef_search {per_k[str(k)]['ef_search']}"
            f" | median ms: hnsw {per_k[str(k)]['median_ms']['hnsw']:.2f},"
            f" exact {per_k[str(k)]['median_ms']['exact']:.2f}"
        )
    out: dict[str, Any] = {
        "embedded_chunks": n_chunks,
        "embedding_model": model,
        "plans": plans,
        "k": per_k,
        "per_query": per_query,
    }
    if args.set == "questions":
        passed, reasons = verdict(summaries)
        out["verdict"] = {"passed": passed, "reasons": reasons}
        print(f"  PASS RULE: {'PASS' if passed else 'FAIL'} {'; '.join(reasons)}")
    return out


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--set", choices=["stored", "questions"], required=True)
    parser.add_argument("--n", type=int, default=30, help="stored set: queries per preset")
    parser.add_argument("--questions", type=Path, default=QUESTIONS)
    parser.add_argument("--k", type=int, nargs="+", default=[10, 50])
    parser.add_argument("--ef-search", type=int, default=None, help="widen the HNSW walk")
    parser.add_argument("--max-requests", type=int, default=None, help="default: uncached count")
    parser.add_argument("--yes", action="store_true", help="do not ask before spending")
    args = parser.parse_args()

    questions: list[Query] | None = None
    if args.set == "questions":
        embedded = embed_questions(args)
        if isinstance(embedded, int):
            return embedded
        questions = embedded

    report: dict[str, Any] = {
        "date": date.today().isoformat(),
        "set": args.set,
        "git": git_state(),
        "k": args.k,
        "ef_search_arg": args.ef_search,
        "near_tie": NEAR_TIE,
        "pass_rule": {str(k): {"min_mean": m, "min_query": q} for k, (m, q) in PASS_RULE.items()},
        "presets": {},
    }
    if args.set == "questions":
        report["questions_file"] = str(args.questions.relative_to(ROOT))
    plans_ok = True
    with psycopg.connect(get_settings().database_url, autocommit=True) as conn:
        version = conn.execute("SELECT extversion FROM pg_extension WHERE extname = 'vector'")
        row = version.fetchone()
        report["pgvector"] = str(row[0]) if row else None
        for config in CHUNK_CONFIGS:
            queries = questions if questions is not None else stored_queries(conn, config, args.n)
            if not queries:
                print(f"preset {config}: no queries")
                return EXIT_FAILED
            result = run_preset(conn, config, queries, args)
            if result is None:
                return EXIT_FAILED
            plans_ok &= all(p["ok"] for p in result["plans"].values())
            report["presets"][config] = result
    report["plans_ok"] = plans_ok
    RESULTS.mkdir(parents=True, exist_ok=True)
    ef = f"_ef{args.ef_search}" if args.ef_search else ""
    path = RESULTS / f"ann_vs_exact_{args.set}{ef}_{report['date']}.json"
    path.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(f"\nWrote {path.relative_to(ROOT)}")
    if not plans_ok:
        print("A plan is not what it must be: the numbers above do not compare what they claim.")
        return EXIT_FAILED
    return EXIT_OK


if __name__ == "__main__":
    sys.exit(main())
