"""Measure retrieval on the DEV golden split: 12 runs, zero API calls (D-030).

    cd backend && uv run python ../scripts/eval_retrieval.py --dry-run
    cd backend && uv run python ../scripts/eval_retrieval.py

Runs: vector / keyword / hybrid (RRF k=60) x small / large, embed_input with_context,
each with collapse off and on (app.evaluation.retrieval_eval). Only dev questions are
loaded (tuning_questions); the other split is never opened here.

Zero API calls: question vectors come from the disk cache through an embedder that
refuses to send; a cache miss stops the run before any file is written. No key is read.
Step 0 (read-only, also in --dry-run): every chunk of both presets must be embedded with
gemini-embedding-001@768 from the with_context input, and every dev question must have
a cached RETRIEVAL_QUERY vector. The database is only read.

Writes eval/results/retrieval_dev_with_context_<date>.json (never overwrites).
Exit codes: 0 = done; 1 = a check failed or an error.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from datetime import date
from typing import Any

import psycopg

from app.config import get_settings
from app.corpus.manifest import REPO_ROOT
from app.embedding.base import Embedder, EmbeddingError
from app.embedding.cache import CachedEmbedder, EmbeddingCache
from app.embedding.gemini import DEFAULT_DIMENSIONS, DEFAULT_MODEL
from app.evaluation.embed_golden import is_cached
from app.evaluation.golden import DEV_PATH, file_sha256
from app.evaluation.retrieval_eval import (
    RUNS,
    SETTINGS,
    OfflineOnly,
    db_retriever,
    load_dev_questions,
    measure,
    readiness_problems,
    require_dev,
)
from app.ingestion.store import EmbedInputMode

EXIT_OK, EXIT_FAILED = 0, 1
MODE: EmbedInputMode = "with_context"
MODEL_ID = f"{DEFAULT_MODEL}@{DEFAULT_DIMENSIONS}"
RESULTS = REPO_ROOT / "eval" / "results"


def git_state() -> dict[str, Any]:
    def run(*cmd: str) -> str:
        return subprocess.run(cmd, cwd=REPO_ROOT, capture_output=True, text=True).stdout.strip()

    return {
        "commit": run("git", "rev-parse", "HEAD"),
        "dirty": bool(run("git", "status", "--porcelain")),
    }


def fmt(summary: dict[str, Any], group: str, metric: str) -> str:
    s = summary[group][metric]
    return "-" if s["mean"] is None else f"{s['mean']:.2f}"


def print_table(runs: list[dict[str, Any]]) -> None:
    print(
        f"{'run':<30}{'n':>3}{'R@3':>6}{'R@5':>6}{'R@10':>6}{'MRR':>6}"
        f"{'nM':>4}{'MR@10':>7}{'chars@10':>10}"
    )
    for r in runs:
        a = r["summary"]["all"]
        n, nm = a["single"]["rr"]["n"], a["multi"]["recall@10"]["n"]
        print(
            f"{r['run']:<30}{n:>3}"
            f"{fmt(a, 'single', 'recall@3'):>6}{fmt(a, 'single', 'recall@5'):>6}"
            f"{fmt(a, 'single', 'recall@10'):>6}{fmt(a, 'single', 'rr'):>6}{nm:>4}"
            f"{fmt(a, 'multi', 'recall@10'):>7}{a['chars_mean_all_questions']['chars@10']:>10}"
        )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--dry-run", action="store_true", help="step 0 checks only, no search")
    args = parser.parse_args(argv)

    questions = load_dev_questions()
    require_dev(questions)
    out = RESULTS / f"retrieval_dev_{MODE}_{date.today().isoformat()}.json"
    cache = EmbeddingCache()
    try:
        missing = [
            q.id
            for q in questions
            if not is_cached(cache, DEFAULT_MODEL, DEFAULT_DIMENSIONS, q.question)
        ]
        with psycopg.connect(get_settings().database_url, autocommit=True) as conn:
            problems = readiness_problems(conn, MODEL_ID, MODE)
            if missing:
                problems.append(
                    f"{len(missing)} dev question(s) without a cached query vector: {missing}"
                )
            n_dev = len(questions)
            print(f"Dev questions: {n_dev} (dev.jsonl sha256 {file_sha256(DEV_PATH)[:16]}...)")
            print(f"Query vectors cached: {n_dev - len(missing)} of {n_dev}")
            chunks_ok = not any("preset" in p for p in problems)
            print(f"Every chunk of both presets embedded with {MODEL_ID} + {MODE}: {chunks_ok}")
            searches = n_dev * (len(RUNS) + 2)
            print(f"Runs: {len(RUNS)}; searches: {searches} (incl. 2 vector runs for top_cosine)")
            exists = " (EXISTS: will refuse)" if out.exists() else ""
            print(f"Output: {out.relative_to(REPO_ROOT)}{exists}")
            if problems:
                print("\nStep 0 FAILED:")
                for p in problems:
                    print(f"  {p}")
                return EXIT_FAILED
            print("Step 0 passed.")
            if args.dry_run:
                print("Dry run: no search made, nothing written.")
                return EXIT_OK
            if out.exists():
                print(f"{out.name} exists; not overwritten.", file=sys.stderr)
                return EXIT_FAILED

            raw = CachedEmbedder(OfflineOnly(DEFAULT_MODEL, DEFAULT_DIMENSIONS), cache)
            try:
                runs = measure(questions, db_retriever(conn, Embedder(raw)))
            except EmbeddingError as exc:
                print(f"FAILED: {exc}", file=sys.stderr)
                return EXIT_FAILED
        if raw.misses:
            print(f"FAILED: {raw.misses} cache misses", file=sys.stderr)
            return EXIT_FAILED
        report = {
            "meta": {
                "date": date.today().isoformat(),
                "split": "dev",
                "git": git_state(),
                "dev_jsonl_sha256": file_sha256(DEV_PATH),
                "question_ids": sorted(q.id for q in questions),
                "embedding_model": MODEL_ID,
                "embed_input": MODE,
                "query_cache": {"hits": raw.hits, "misses": raw.misses, "api_calls": 0},
                **SETTINGS,
            },
            "runs": runs,
        }
        RESULTS.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(report, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
        print()
        print_table(runs)
        print(f"\nQuery cache: hits {raw.hits}, misses {raw.misses}; API calls: 0")
        print(f"Wrote {out.relative_to(REPO_ROOT)}")
        print(SETTINGS["note"])
        return EXIT_OK
    finally:
        cache.close()


if __name__ == "__main__":
    raise SystemExit(main())
