"""(c2) Rerank, stage 1 (retrieval only): the vector top 10 vs the answer model's
rerank of the vector top 50, on the dev questions (D-030b pre-registration).

    cd backend && uv run python ../scripts/eval_rerank.py run --dry-run     # no calls
    cd backend && uv run python ../scripts/eval_rerank.py run               # asks first
    cd backend && uv run python ../scripts/eval_rerank.py metrics           # no calls

run: --set all (default: old 35 + new 36 = 71 questions), old35 or 6b. Questions come
only through the dev loaders (tuning_questions); the test split is never opened.
Query vectors come from the disk cache only. Rerank calls: gemini answer model from
ANSWER_MODEL, temperature 0, max output 256 tokens, 10 s timeout, schema rerank-v1,
cached on disk in data/cache/rerank.sqlite. Uncached calls are paced at one per 5 s;
the cap is new calls + 3 (retries included); every call is charged to the answer
ledger (450/day, Pacific quota day) before it is sent. A cap, budget or quota stop
exits 2 and keeps the records made so far; a rerun reuses the cache. Writes
eval/results/rerank_dev_<date>.json (an existing complete file is not overwritten).

metrics: finds and recall@10, vector vs reranked, paired per question, for old35,
new32 and header4 apart; fallbacks, invalid labels, latency and tokens per call; and
gate A (needs both sets). Writes eval/results/rerank_metrics_dev_<date>.json.

Exit codes: 0 ok, 1 failed, 2 stopped (cap, budget, quota, or cancelled).
"""

from __future__ import annotations

import argparse
import json
import statistics
import sys
from datetime import date
from pathlib import Path
from typing import Any

import psycopg

from app.config import Settings, get_settings
from app.corpus.manifest import REPO_ROOT
from app.embedding.base import Embedder, EmbeddingError
from app.embedding.cache import CachedEmbedder, EmbeddingCache
from app.embedding.gemini import DEFAULT_DIMENSIONS, DEFAULT_MODEL
from app.evaluation.answer_eval import COLLAPSE, CONFIG, PACE_S, RETRY_SLACK, STRATEGY
from app.evaluation.golden import DEV_6B_PATH, DEV_PATH, file_sha256, tuning_questions
from app.evaluation.rerank_eval import compute, plan_rerank, report_lines, rerank_cap, run_rerank
from app.evaluation.retrieval_eval import OfflineOnly, load_dev_questions
from app.generation.cache import AnswerCache
from app.generation.factory import gemini_answer_model
from app.generation.gemini import answer_budget
from app.generation.model import ModelError, ModelUnavailable
from app.retrieval.rerank import (
    POOL,
    RERANK_MAX_OUTPUT_TOKENS,
    RERANK_SCHEMA_VERSION,
    RERANK_TIMEOUT_S,
    TOP,
)

EXIT_OK, EXIT_FAILED, EXIT_STOPPED = 0, 1, 2
RESULTS = REPO_ROOT / "eval" / "results"
RERANK_CACHE = REPO_ROOT / "data" / "cache" / "rerank.sqlite"
TOKENS_PER_MINUTE_LIMIT = 250_000  # Flash Lite free tier (CLAUDE.md)
CHARS_PER_TOKEN_SAFE = 3  # the limiter's safe assumption (CLAUDE.md, D-020)


def git_state() -> dict[str, Any]:
    import subprocess

    def run(*cmd: str) -> str:
        return subprocess.run(cmd, cwd=REPO_ROOT, capture_output=True, text=True).stdout.strip()

    return {"commit": run("git", "rev-parse", "HEAD"),
            "dirty": bool(run("git", "status", "--porcelain"))}  # fmt: skip


def write(path: Path, report: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(report, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")


def existing_complete(path: Path) -> bool:
    if not path.exists():
        return False
    return bool(json.loads(path.read_text(encoding="utf-8"))["meta"].get("complete"))


def question_sets(which: str) -> dict[str, list[Any]]:
    out: dict[str, list[Any]] = {}
    if which in ("all", "old35"):
        out["old35"] = load_dev_questions()
    if which in ("all", "6b"):
        out["new36"] = tuning_questions(DEV_6B_PATH)
    return out


def cmd_run(args: argparse.Namespace, settings: Settings) -> int:
    sets = question_sets(args.which)
    out = args.out or RESULTS / f"rerank_dev_{date.today().isoformat()}.json"
    key = settings.gemini_api_key
    if not settings.answer_model or key is None or not key.get_secret_value().strip():
        print("ANSWER_MODEL and GEMINI_API_KEY must be set in backend/.env.")
        return EXIT_FAILED
    emb_cache, cache = EmbeddingCache(), AnswerCache(RERANK_CACHE)
    ledger = answer_budget(settings.answer_ledger_path, settings.answer_daily_request_budget)
    try:
        model, raw = gemini_answer_model(
            settings, cache, max_requests=0, budget=ledger,
            max_output_tokens=RERANK_MAX_OUTPUT_TOKENS, timeout=RERANK_TIMEOUT_S,
            schema_version=RERANK_SCHEMA_VERSION,
        )  # fmt: skip
        offline = CachedEmbedder(OfflineOnly(DEFAULT_MODEL, DEFAULT_DIMENSIONS), emb_cache)
        with psycopg.connect(settings.database_url, autocommit=True) as conn:
            try:
                planned = plan_rerank(conn, Embedder(offline), sets, cache, model)
            except EmbeddingError as exc:
                print(f"FAILED: {exc}")
                return EXIT_FAILED
        new = sum(p.needs_call for p in planned)
        cap = rerank_cap(new)
        files = {"old35": DEV_PATH, "new36": DEV_6B_PATH}
        print(
            f"Questions: {len(planned)} "
            + ", ".join(
                f"{n} {len(qs)} ({files[n].name} sha256 {file_sha256(files[n])[:16]}...)"
                for n, qs in sets.items()
            )  # fmt: skip
            + f"; query vectors from cache: hits {offline.hits}, misses {offline.misses}, "
            "embedding calls 0."
        )
        print(
            f"Rerank model {settings.answer_model} ({raw.settings_key()}; timeout "
            f"{RERANK_TIMEOUT_S:.0f} s; schema {RERANK_SCHEMA_VERSION}); pool: {STRATEGY}/"
            f"{CONFIG} top {POOL}, collapse={COLLAPSE}; top {TOP} kept."
        )
        for name in sets:
            rows = [p for p in planned if p.set == name]
            sizes = [len(p.pool.chunks) for p in rows]
            new_set = sum(p.needs_call for p in rows)
            empty = sum(not p.pool.chunks for p in rows)
            prefix = sum([str(c.chunk_id) for c in p.pool.chunks[:TOP]]
                         == [str(c.chunk_id) for c in p.baseline.chunks] for p in rows)  # fmt: skip
            print(
                f"  {name}: {len(rows)} questions; pool size min {min(sizes)}, median "
                f"{statistics.median(sizes):g}, max {max(sizes)}; cached "
                f"{len(rows) - new_set - empty}, new {new_set}, empty pool {empty}; pool top "
                f"{TOP} equal to the vector baseline in {prefix} of {len(rows)}"
            )
        chars = [p.prompt_chars for p in planned if p.needs_call] or [0]
        est_max = max(chars) // CHARS_PER_TOKEN_SAFE
        per_min = int(60 / PACE_S)
        print(
            f"Prompt size (new calls): mean {statistics.mean(chars):,.0f} chars, max "
            f"{max(chars):,} chars; safe estimate (3 chars/token) up to {est_max:,} tokens per "
            f"call; at {per_min} calls/min at most {est_max * per_min:,} tokens/min "
            f"(limit {TOKENS_PER_MINUTE_LIMIT:,})."
        )
        print(
            f"Rerank calls to send: {new}; request cap: {cap}"
            f"{f' ({new} + {RETRY_SLACK} retry slack)' if new else ''}; "
            f"pace 1 per {PACE_S:.0f} s (about {new * PACE_S / 60:.1f} min).\n"
            f"Answer ledger (shared): {ledger.used_today()} of {ledger.limit} used, "
            f"{ledger.remaining()} left (quota day {ledger.quota_day()}, Pacific).\n"
            f"Output: {out.relative_to(REPO_ROOT) if out.is_relative_to(REPO_ROOT) else out}"
            f"{' (EXISTS and complete: will refuse)' if existing_complete(out) else ''}"
        )
        if est_max * per_min > TOKENS_PER_MINUTE_LIMIT:
            print("The token estimate is over the per-minute limit at this pace.")
            return EXIT_STOPPED
        if cap > ledger.remaining():
            print("Not enough answer budget left today for this run (cap included).")
            return EXIT_STOPPED
        if args.dry_run:
            print("Dry run: nothing was sent.")
            return EXIT_OK
        if existing_complete(out):
            print(f"{out.name} exists and is complete; not overwritten.", file=sys.stderr)
            return EXIT_FAILED
        if cap and not (args.yes or input(f"Type 'yes' to send up to {cap} rerank "
                                          "request(s): ").strip() == "yes"):  # fmt: skip
            print("Cancelled. Nothing was sent.")
            return EXIT_STOPPED
        raw.max_requests_per_run = cap
        done: list[dict[str, Any]] = []
        code, stop = EXIT_OK, None
        try:
            run_rerank(planned, model, failed_attempts=lambda: raw.failed_attempts,
                       on_record=done.append)  # fmt: skip
        except ModelUnavailable as exc:
            code, stop = EXIT_STOPPED, str(exc)
        except ModelError as exc:
            code, stop = EXIT_FAILED, str(exc)
        report = {
            "meta": {
                "date": date.today().isoformat(),
                "split": "dev",
                "set": args.which,
                "complete": len(done) == len(planned),
                "stopped": stop,
                "git": git_state(),
                "questions": {
                    n: {"file": files[n].name, "sha256": file_sha256(files[n])} for n in sets
                },  # fmt: skip
                "rerank_model": settings.answer_model,
                "rerank_settings": raw.settings_key(),
                "schema_version": RERANK_SCHEMA_VERSION,
                "timeout_s": RERANK_TIMEOUT_S,
                "retrieval": {
                    "strategy": STRATEGY,
                    "config": CONFIG,
                    "collapse": COLLAPSE,
                    "pool": POOL,
                    "top": TOP,
                },  # fmt: skip
                "requests_sent": raw.requests_sent,
                "cache": {"hits": model.hits, "misses": model.misses},
                "failed_attempts": len(raw.failed_attempts),
                "cap": cap,
            },
            "records": done,
        }
        write(out, report)
        print(
            f"\nDone {len(done)} of {len(planned)}; requests sent {raw.requests_sent} "
            f"(cap {cap}); failed attempts {len(raw.failed_attempts)}; "
            f"rerank cache hits {model.hits}, misses {model.misses}.\n"
            f"Answer ledger now: {ledger.used_today()} of {ledger.limit} used.\n"
            f"Wrote {out}"
        )
        if stop:
            print(f"Stopped: {stop}")
        return code
    finally:
        emb_cache.close()
        cache.close()


def cmd_metrics(args: argparse.Namespace) -> int:
    path = args.results
    if path is None:
        files = sorted(RESULTS.glob("rerank_dev_*.json"))
        path = files[-1] if files else None
    if path is None or not path.exists():
        print("No rerank results file: run the run step first.")
        return EXIT_FAILED
    data = json.loads(path.read_text(encoding="utf-8"))
    meta = data["meta"]
    if not meta.get("complete"):
        print(f"{path.name} is not complete.")
        return EXIT_FAILED
    result = compute(data["records"])
    if meta.get("set") != "all":
        result["gate_a"] = {"passed": None, "reasons": ["not computed: needs both sets"]}
    print(f"Results: {path.name} ({len(data['records'])} questions, set {meta.get('set')}).")
    for line in report_lines(result):
        print(line)
    out = args.out or RESULTS / f"rerank_metrics_dev_{date.today().isoformat()}.json"
    write(out, {"meta": {"date": date.today().isoformat(), "split": "dev", "git": git_state(),
                         "results_file": path.name, "set": meta.get("set"),
                         "definitions": "DECISIONS.md D-030 (finds), D-030b (c2, gate A)"},
                **result})  # fmt: skip
    print(f"\nWrote {out}")
    return EXIT_OK


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n\n")[0])
    sub = parser.add_subparsers(dest="step", required=True)
    r = sub.add_parser("run")
    r.add_argument("--dry-run", action="store_true")
    r.add_argument("--yes", action="store_true")
    r.add_argument("--set", choices=("all", "old35", "6b"), default="all", dest="which")
    r.add_argument("--out", type=Path)
    m = sub.add_parser("metrics")
    m.add_argument("--results", type=Path)
    m.add_argument("--out", type=Path)
    args = parser.parse_args(argv)
    if args.step == "metrics":
        return cmd_metrics(args)
    return cmd_run(args, get_settings())


if __name__ == "__main__":
    raise SystemExit(main())
