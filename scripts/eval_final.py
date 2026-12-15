"""Day 4: the final test run of the product pipeline (D-030 pre-registration, D-032).

    cd backend && uv run python -I ../scripts/eval_final.py freeze           # print the freeze
    cd backend && uv run python -I ../scripts/eval_final.py rerank --dry-run
    cd backend && uv run python -I ../scripts/eval_final.py rerank           # 105 rerank calls
    cd backend && uv run python -I ../scripts/eval_final.py answer --dry-run
    cd backend && uv run python -I ../scripts/eval_final.py answer           # 105 answer calls
    cd backend && uv run python -I ../scripts/eval_final.py judge --dry-run  # Groq, descriptive
    cd backend && uv run python -I ../scripts/eval_final.py metrics

The test split opens only through final_questions() (sha256 check). Every real step
refuses unless the working tree is clean, the code is unchanged since the freeze
commit, and every value in eval/freeze_day4.json matches (a dry run only reports).
The answer step calls the product's answer() with its defaults and a rerank model that
only reads the rerank cache. Each repeat has its own cache entries (salt "repeat=r").
Calls are paced at one per 5 s; each step's cap is its new calls + 3; both Gemini
steps count in the 450/day answer ledger. A cap, budget, 429 or 503 stop exits with 2;
every reply received is cached, so a resume pays only for the rest.
Printed: counts, ids and aggregates only (no question, answer or chunk text). The
API keys are never printed.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from collections.abc import Callable
from dataclasses import asdict
from datetime import date
from pathlib import Path
from typing import Any

import psycopg

from app.config import Settings, get_settings
from app.corpus.manifest import REPO_ROOT
from app.embedding.base import Embedder, EmbeddingError
from app.embedding.budget import DailyBudget
from app.embedding.cache import CachedEmbedder, EmbeddingCache
from app.embedding.gemini import DEFAULT_DIMENSIONS, DEFAULT_MODEL
from app.evaluation import final_eval as fe
from app.evaluation.answer_eval import PACE_S, RETRY_SLACK, build_judge_tasks, chunk_hits
from app.evaluation.golden import TEST_PATH, file_sha256, final_questions
from app.evaluation.groq import (
    JUDGE_MAX_OUTPUT_TOKENS,
    TOKENS_PER_MINUTE,
    GroqJudgeModel,
    TokenLedger,
    estimate_tokens,
    settings_key,
)
from app.evaluation.judge import run_task, task_prompt
from app.evaluation.rerank_eval import CacheOnly, RerankCacheMiss
from app.evaluation.retrieval_eval import OfflineOnly, load_dev_questions, require_dev
from app.generation.answer import DEFAULT_STRATEGY
from app.generation.cache import DEFAULT_RERANK_CACHE, AnswerCache, CachedAnswerModel, cache_key
from app.generation.factory import gemini_answer_model, gemini_rerank_model
from app.generation.gemini import MAX_ATTEMPTS, GeminiAnswerModel, answer_budget
from app.generation.model import ModelError, ModelUnavailable
from app.generation.output import SCHEMA_VERSION
from app.retrieval.rerank import POOL, RERANK_SCHEMA_VERSION

EXIT_OK, EXIT_FAILED, EXIT_STOPPED = 0, 1, 2
RESULTS = REPO_ROOT / "eval" / "results"
JUDGE_CACHE = REPO_ROOT / "data" / "cache" / "judge.sqlite"
DEV_RERANK_ANSWERS = RESULTS / "answers_rerank_dev_2026-12-15.json"  # D-030b (c2) stage 2
FROZEN_CODE = ("backend", "scripts")
# Paths that must have no uncommitted change for a real step. Result files under
# eval/results are written between steps, so they are not part of this check.
MUST_BE_CLEAN = (*FROZEN_CODE, "eval/golden", "eval/freeze_day4.json", "DECISIONS.md")


def git(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["git", *args], cwd=REPO_ROOT, capture_output=True, text=True)


def git_state() -> dict[str, Any]:
    return {
        "commit": git("rev-parse", "HEAD").stdout.strip(),
        "dirty": bool(git("status", "--porcelain").stdout.strip()),
    }


def write(path: Path, report: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(report, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")


def read(path: Path) -> dict[str, Any]:
    data: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
    return data


def latest(pattern: str) -> Path | None:
    files = sorted(RESULTS.glob(pattern))
    return files[-1] if files else None


def confirm(args: argparse.Namespace, what: str) -> bool:
    if args.yes:
        return True
    return input(f"Type 'yes' to send {what}: ").strip() == "yes"


def rel(path: Path) -> str:
    return str(path.relative_to(REPO_ROOT)) if path.is_relative_to(REPO_ROOT) else str(path)


# ---------------------------------------------------------------- freeze


def model_settings(settings: Settings) -> tuple[str, str]:
    """(answer settings key, rerank settings key), built without sending anything."""
    budget = DailyBudget(None, 0)
    cache = AnswerCache(Path(":memory:"))
    try:
        _, a = gemini_answer_model(settings, cache, max_requests=0, budget=budget)
        _, r = gemini_rerank_model(settings, cache, max_requests=0, budget=budget)
        return a.settings_key(), r.settings_key()
    finally:
        cache.close()


def current_freeze(settings: Settings) -> dict[str, Any]:
    a, r = model_settings(settings)
    return fe.freeze_values(settings, a, r)


def freeze_check(settings: Settings) -> list[str]:
    """Problems that stop a real step: none means the run is the frozen one."""
    problems: list[str] = []
    if not fe.FREEZE_PATH.exists():
        return [f"{rel(fe.FREEZE_PATH)} does not exist (the freeze is not recorded)"]
    expected = read(fe.FREEZE_PATH)
    problems += fe.freeze_problems(expected, current_freeze(settings))
    if git("status", "--porcelain", "--", *MUST_BE_CLEAN).stdout.strip():
        problems.append(f"uncommitted changes under {', '.join(MUST_BE_CLEAN)}")
    commit = str(expected.get("commit", ""))
    if git("cat-file", "-e", f"{commit}^{{commit}}").returncode != 0:
        problems.append(f"freeze commit {commit[:12]} is not in this repository")
    elif git("diff", "--quiet", commit, "HEAD", "--", *FROZEN_CODE).returncode != 0:
        problems.append(f"code under {FROZEN_CODE} changed since the freeze commit {commit[:12]}")
    return problems


def report_freeze(settings: Settings, dry_run: bool) -> bool:
    """Prints the freeze status; True when a real step may run."""
    problems = freeze_check(settings)
    if not problems:
        commit = str(read(fe.FREEZE_PATH)["commit"])
        print(f"Freeze: OK (commit {commit[:12]}, {rel(fe.FREEZE_PATH)}, code unchanged).")
        return True
    print("Freeze: NOT OK" + (" (a real step would refuse):" if dry_run else ":"))
    for p in problems:
        print(f"  - {p}")
    return False


def cmd_freeze(args: argparse.Namespace, settings: Settings) -> int:
    values = current_freeze(settings)
    if args.write:
        if git_state()["dirty"]:
            print("Refused: commit the freeze code first (the working tree is not clean).")
            return EXIT_FAILED
        values = {"commit": git_state()["commit"], **values}
        write(fe.FREEZE_PATH, values)
        print(f"Wrote {rel(fe.FREEZE_PATH)} for commit {values['commit'][:12]}.")
    shown = {k: v for k, v in values.items() if k != "files"}
    print(json.dumps(shown, indent=1))
    print(f"files: {len(values['files'])} frozen code files (sha256 each).")
    return EXIT_OK


# ---------------------------------------------------------------- shared setup


class Setup:
    """Caches, the ledger and the offline embedder; closed by close()."""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.emb_cache = EmbeddingCache()
        self.offline = CachedEmbedder(OfflineOnly(DEFAULT_MODEL, DEFAULT_DIMENSIONS),
                                      self.emb_cache)  # fmt: skip
        self.rr_cache = AnswerCache(DEFAULT_RERANK_CACHE)
        self.ans_cache = AnswerCache()
        self.ledger = answer_budget(settings.answer_ledger_path,
                                    settings.answer_daily_request_budget)  # fmt: skip

    def close(self) -> None:
        self.emb_cache.close()
        self.rr_cache.close()
        self.ans_cache.close()
        self.ledger.close()

    def rerank_models(self, raw: Any) -> dict[int, CachedAnswerModel]:
        return {r: CachedAnswerModel(raw, self.rr_cache, self.rerank_settings(),
                                     RERANK_SCHEMA_VERSION, fe.salt(r))
                for r in range(1, fe.REPEATS + 1)}  # fmt: skip

    def rerank_settings(self) -> str:
        return model_settings(self.settings)[1]

    def ledger_line(self) -> str:
        return (f"Answer ledger (rerank + answer calls): {self.ledger.used_today()} of "
                f"{self.ledger.limit} used, {self.ledger.remaining()} left "
                f"(quota day {self.ledger.quota_day()}, Pacific).")  # fmt: skip


def questions_line(questions: list[Any]) -> str:
    return (f"Test questions: {len(questions)} through final_questions() "
            f"({TEST_PATH.name} sha256 {file_sha256(TEST_PATH)[:16]}..., matches the "
            f"frozen hash).")  # fmt: skip


def send(
    args: argparse.Namespace,
    raw: GeminiAnswerModel,
    ledger: DailyBudget,
    new: int,
    cap: int,
    run: Callable[[Callable[[dict[str, Any]], None]], Any],
    total: int,
    out: Path,
    meta: dict[str, Any],
    what: str,
) -> int:
    """Confirm, send at the pace, write the file (partial on a stop)."""
    if new > ledger.remaining():
        print("Not enough answer ledger left today for this step.")
        return EXIT_STOPPED
    if cap and not confirm(args, f"up to {cap} {what} request(s) to Gemini"):
        print("Cancelled. Nothing was sent.")
        return EXIT_STOPPED
    raw.max_requests_per_run = cap
    done: list[dict[str, Any]] = []
    code, stop = EXIT_OK, None
    try:
        run(done.append)
    except ModelUnavailable as exc:
        code, stop = EXIT_STOPPED, str(exc)
    except ModelError as exc:
        code, stop = EXIT_FAILED, str(exc)
    causes: dict[str, int] = {}
    for f in raw.failed_attempts:
        key = f"HTTP {f.status}" if f.status is not None else "network/timeout"
        causes[key] = causes.get(key, 0) + 1
    report = {
        "meta": {
            "date": date.today().isoformat(),
            "split": "test",
            "complete": len(done) == total,
            "stopped": stop,
            "git": git_state(),
            **meta,
            "model": raw.model_id,
            "settings": raw.settings_key(),
            "requests_sent": raw.requests_sent,
            "failed_attempts": len(raw.failed_attempts),
            "failed_by_cause": causes,
            "cap": cap,
        },
        "records": done,
    }
    write(out, report)
    print(
        f"\nDone {len(done)} of {total}; requests sent {raw.requests_sent} (cap {cap}); "
        f"failed attempts {len(raw.failed_attempts)} {causes or ''}.\n"
        f"Answer ledger now: {ledger.used_today()} of {ledger.limit} used, "
        f"{ledger.remaining()} left.\nWrote {rel(out)}"
    )
    if stop:
        print(f"Stopped: {stop}")
    return code


# ---------------------------------------------------------------- rerank


def cmd_rerank(args: argparse.Namespace, settings: Settings) -> int:
    ok = report_freeze(settings, args.dry_run)
    if not ok and not args.dry_run:
        return EXIT_FAILED
    questions = final_questions()
    print(questions_line(questions))
    s = Setup(settings)
    try:
        raw: GeminiAnswerModel
        _, raw = gemini_rerank_model(settings, s.rr_cache, max_requests=0, budget=s.ledger,
                                     max_attempts=MAX_ATTEMPTS)  # fmt: skip
        models = s.rerank_models(raw)
        with psycopg.connect(settings.database_url, autocommit=True) as conn:
            try:
                planned = fe.plan_rerank(conn, Embedder(s.offline), questions, s.rr_cache, models)
            except EmbeddingError as exc:
                print(f"FAILED: {exc}")
                return EXIT_FAILED
            new = sum(p.needs_call for p in planned)
            cap = fe.cap_for(new)
            empty = sum(not p.pool.chunks for p in planned)
            same = sum(p.pool_first10_is_k10 for p in planned if p.repeat == 1)
            print(
                f"Query vectors from cache: hits {s.offline.hits}, misses {s.offline.misses}, "
                f"embedding calls 0.\n"
                f"Pool: vector top {POOL}, {DEFAULT_STRATEGY}/{fe.CONFIG}, collapse on; "
                f"pool first 10 == vector k=10 retrieval in {same} of {len(questions)}.\n"
                f"Rerank: {len(planned)} items ({fe.REPEATS} repeats x {len(questions)}); "
                f"cached {len(planned) - new - empty}, new {new}, empty pool {empty}.\n"
                f"Rerank calls to send: {new}; request cap: {cap}"
                f"{f' ({new} + {RETRY_SLACK} retry slack)' if new else ''}; "
                f"pace 1 per {PACE_S:.0f} s (about {new * PACE_S / 60:.1f} min); "
                f"{MAX_ATTEMPTS} attempts per call, a stop ends the run (no fallback).\n"
                f"Answer step afterwards: up to {len(planned)} answer calls "
                f"(cap {fe.cap_for(len(planned))}); exact count from `answer --dry-run` once "
                f"the rerank step is complete.\n{s.ledger_line()}"
            )
            out = RESULTS / f"final_rerank_test_{date.today().isoformat()}.json"
            print(f"Output: {rel(out)}")
            if args.dry_run:
                print("Dry run: nothing was sent.")
                return EXIT_OK
            meta = {"step": "rerank", "freeze": str(read(fe.FREEZE_PATH)["commit"]),
                    "repeats": fe.REPEATS, "questions_sha256": file_sha256(TEST_PATH),
                    "rerank_cache_hits_before": len(planned) - new - empty}  # fmt: skip
            return send(args, raw, s.ledger, new, cap,
                        lambda on: fe.run_rerank(planned, models, on_record=on),
                        len(planned), out, meta, "rerank")  # fmt: skip
    finally:
        s.close()


# ---------------------------------------------------------------- answer


def cmd_answer(args: argparse.Namespace, settings: Settings) -> int:
    ok = report_freeze(settings, args.dry_run)
    if not ok and not args.dry_run:
        return EXIT_FAILED
    questions = final_questions()
    print(questions_line(questions))
    s = Setup(settings)
    try:
        raw: GeminiAnswerModel
        _, raw = gemini_answer_model(settings, s.ans_cache, max_requests=0, budget=s.ledger)
        answer_models = {r: CachedAnswerModel(raw, s.ans_cache, raw.settings_key(),
                                              SCHEMA_VERSION, fe.salt(r))
                         for r in range(1, fe.REPEATS + 1)}  # fmt: skip
        rr_models = s.rerank_models(CacheOnly(raw.model_id))
        emb = Embedder(s.offline)
        with psycopg.connect(settings.database_url, autocommit=True) as conn:
            try:
                planned = fe.plan_answers(conn, emb, questions, rr_models, s.ans_cache,
                                          answer_models)  # fmt: skip
            except EmbeddingError as exc:
                print(f"FAILED: {exc}")
                return EXIT_FAILED
            except RerankCacheMiss:
                hits = sum(m.hits for m in rr_models.values())
                print(f"STOPPED before any answer call: a rerank reply is not cached "
                      f"(rerank hits {hits}); finish the rerank step first.")  # fmt: skip
                return EXIT_STOPPED
            new = sum(p.needs_call for p in planned)
            cap = fe.cap_for(new)
            print(
                f"Answer step: the product's answer() with its defaults (vector/small, "
                f"collapse on, k=10, rerank on, min_similarity "
                f"{settings.refusal_min_similarity}); reranked top 10 from the rerank "
                f"cache only.\nAnswers: {len(planned)} items; cached {len(planned) - new}, "
                f"new {new}.\nAnswer calls to send: {new}; request cap: {cap}; pace 1 per "
                f"{PACE_S:.0f} s (about {new * PACE_S / 60:.1f} min).\n{s.ledger_line()}"
            )
            out = RESULTS / f"answers_test_{date.today().isoformat()}.json"
            print(f"Output: {rel(out)}")
            if args.dry_run:
                print("Dry run: nothing was sent.")
                return EXIT_OK
            meta = {"step": "answer", "freeze": str(read(fe.FREEZE_PATH)["commit"]),
                    "repeats": fe.REPEATS, "questions_sha256": file_sha256(TEST_PATH),
                    "min_similarity": settings.refusal_min_similarity}  # fmt: skip
            return send(
                args, raw, s.ledger, new, cap,
                lambda on: fe.run_answers(conn, emb, planned, rr_models, answer_models,
                                          min_similarity=settings.refusal_min_similarity,
                                          failed_attempts=lambda: raw.failed_attempts,
                                          on_record=on),
                len(planned), out, meta, "answer",
            )  # fmt: skip
    finally:
        s.close()


# ---------------------------------------------------------------- judge


def dev_old35_records() -> list[dict[str, Any]]:
    data = read(DEV_RERANK_ANSWERS)
    if not data["meta"]["complete"]:
        raise ValueError(f"{DEV_RERANK_ANSWERS.name} is not complete")
    return [r for r in data["records"] if r.get("set") == "old35"]


def cmd_judge(args: argparse.Namespace, settings: Settings) -> int:
    """Descriptive only: the test answers (3 repeats) and the dev old35 rerank answers,
    for the side-by-side table. Identical prompts are judged once (judge cache)."""
    ok = report_freeze(settings, args.dry_run)
    if not ok and not args.dry_run:
        return EXIT_FAILED
    questions = final_questions()
    path = args.answers or latest("answers_test_*.json")
    if path is None or not read(path)["meta"]["complete"]:
        print("No complete test answers file: finish the answer step first.")
        return EXIT_FAILED
    dev_q = load_dev_questions()
    require_dev(dev_q)
    tasks = [*fe.final_judge_tasks(read(path)["records"], questions),
             *build_judge_tasks(dev_old35_records(), dev_q)]  # fmt: skip
    cache = AnswerCache(JUDGE_CACHE)
    ledger = TokenLedger(settings.judge_ledger_path, settings.judge_daily_token_budget)
    try:
        skey = settings_key()

        def is_new(t: Any) -> bool:
            system, prompt, _ = task_prompt(t)
            return cache.get(cache_key(settings.judge_model, skey, system, prompt)) is None

        new = [t for t in tasks if is_new(t)]
        distinct = {task_prompt(t)[:2] for t in new}
        est = sum(estimate_tokens(s_, p, JUDGE_MAX_OUTPUT_TOKENS) for s_, p in distinct)
        cap = fe.cap_for(len(distinct))
        dev_n = sum(t.task_id.startswith("rerank:") for t in tasks)
        out = RESULTS / f"judge_final_{date.today().isoformat()}.json"
        print(
            f"Judge {settings.judge_model} ({fe.JUDGE_NOTE}; decides nothing).\n"
            f"Tasks: {len(tasks)} (test {len(tasks) - dev_n}, dev old35 {dev_n}); cached "
            f"{len(tasks) - len(new)}, new {len(new)} ({len(distinct)} distinct prompts).\n"
            f"Estimated tokens (upper bound): {est:,}. Judge ledger: {ledger.used_today():,} "
            f"of {ledger.limit:,} used ({ledger.day()}, UTC), {ledger.remaining():,} left.\n"
            f"Request cap {cap}; paced under {TOKENS_PER_MINUTE:,} tokens/min.\n"
            f"Output: {rel(out)}"
        )
        if args.dry_run:
            print("Dry run: nothing was sent.")
            return EXIT_OK
        key = settings.groq_api_key
        if key is None or not key.get_secret_value().strip():
            print("GROQ_API_KEY is not set (put it in backend/.env).")
            return EXIT_FAILED
        if cap and not confirm(args, f"up to {cap} judge request(s) to Groq"):
            print("Cancelled. Nothing was sent.")
            return EXIT_STOPPED
        raw = GroqJudgeModel(key, model=settings.judge_model, ledger=ledger,
                             max_requests_per_run=cap)  # fmt: skip
        model = CachedAnswerModel(raw, cache, raw.settings_key())
        rows: list[dict[str, Any]] = []
        code, stop = EXIT_OK, None
        for t in tasks:
            try:
                rows.append(run_task(model, t))
            except ModelUnavailable as exc:
                code, stop = EXIT_STOPPED, str(exc)
                break
            except ModelError as exc:
                code, stop = EXIT_FAILED, str(exc)
                break
        write(out, {
            "meta": {"date": date.today().isoformat(), "split": "test+dev_old35",
                     "note": fe.JUDGE_NOTE, "complete": len(rows) == len(tasks),
                     "stopped": stop, "git": git_state(), "answers_file": path.name,
                     "dev_answers_file": DEV_RERANK_ANSWERS.name,
                     "judge_model": settings.judge_model, "judge_settings": raw.settings_key(),
                     "requests_sent": raw.requests_sent, "tokens_reported": raw.tokens_reported,
                     "cache": {"hits": model.hits, "misses": model.misses},
                     "failed_attempts": [asdict(f) for f in raw.failed_attempts]},
            "rows": rows,
        })  # fmt: skip
        print(f"\nJudged {len(rows)} of {len(tasks)}; requests sent {raw.requests_sent} "
              f"(cap {cap}); tokens reported {raw.tokens_reported:,}; judge ledger now "
              f"{ledger.used_today():,} of {ledger.limit:,}.\nWrote {rel(out)}")  # fmt: skip
        if stop:
            print(f"Stopped: {stop}")
        return code
    finally:
        cache.close()
        ledger.close()


# ---------------------------------------------------------------- metrics


def cmd_metrics(args: argparse.Namespace, settings: Settings) -> int:
    ok = report_freeze(settings, False)
    if not ok:
        return EXIT_FAILED
    questions = final_questions()
    answers = args.answers or latest("answers_test_*.json")
    reranks = latest("final_rerank_test_*.json")
    if answers is None or reranks is None:
        print("Missing the answers or the rerank file.")
        return EXIT_FAILED
    a, rr = read(answers), read(reranks)
    if not (a["meta"]["complete"] and rr["meta"]["complete"]):
        print("The answers or the rerank file is not complete.")
        return EXIT_FAILED
    judge_path = args.judge or latest("judge_final_*.json")
    judged = None
    if judge_path is not None and read(judge_path)["meta"]["complete"]:
        judged = {r["task_id"]: r for r in read(judge_path)["rows"]}
    ids = {c for x in rr["records"] for c in (*x["vector_top10"], *x["reranked_ids"])}
    with psycopg.connect(settings.database_url, autocommit=True) as conn:
        hits = chunk_hits(conn, sorted(ids))
    dev_q = load_dev_questions()
    dev = {"records": dev_old35_records(), "questions": dev_q,
           "judged": {k: v for k, v in judged.items() if k.startswith("rerank:")}
           if judged is not None else None}  # fmt: skip
    test_judged = (
        {k: v for k, v in judged.items() if not k.startswith("rerank:")} if judged else None
    )
    result = fe.compute_final(a["records"], rr["records"], questions, hits, test_judged, dev)
    out = args.out or RESULTS / f"answer_metrics_test_{date.today().isoformat()}.json"
    write(out, {
        "meta": {"date": date.today().isoformat(), "split": "test", "git": git_state(),
                 "answers_file": answers.name, "rerank_file": reranks.name,
                 "judge_file": judge_path.name if judged is not None and judge_path else None,
                 "dev_answers_file": DEV_RERANK_ANSWERS.name,
                 "definitions": "DECISIONS.md D-030 Day 4 pre-registration, D-030b, D-032"},
        **result,
    })  # fmt: skip
    print("\n".join(fe.report_lines(result)))
    print(f"\nWrote {rel(out)}")
    return EXIT_OK


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n\n")[0])
    sub = parser.add_subparsers(dest="step", required=True)
    f = sub.add_parser("freeze")
    f.add_argument("--write", action="store_true", help=f"write {rel(fe.FREEZE_PATH)}")
    for name in ("rerank", "answer", "judge"):
        p = sub.add_parser(name)
        p.add_argument("--dry-run", action="store_true")
        p.add_argument("--yes", action="store_true")
        if name == "judge":
            p.add_argument("--answers", type=Path)
    m = sub.add_parser("metrics")
    m.add_argument("--answers", type=Path)
    m.add_argument("--judge", type=Path)
    m.add_argument("--out", type=Path)
    args = parser.parse_args(argv)
    settings = get_settings()
    steps = {"freeze": cmd_freeze, "rerank": cmd_rerank, "answer": cmd_answer,
             "judge": cmd_judge, "metrics": cmd_metrics}  # fmt: skip
    return steps[args.step](args, settings)


if __name__ == "__main__":
    sys.exit(main())
