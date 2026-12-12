"""The dev answer run and its judge run (D-030 pre-registration, 2026-12-11).

    cd backend && uv run python ../scripts/eval_answers.py answer --dry-run
    cd backend && uv run python ../scripts/eval_answers.py answer            # asks first
    cd backend && uv run python ../scripts/eval_answers.py judge --dry-run
    cd backend && uv run python ../scripts/eval_answers.py judge --probe 3   # asks first
    cd backend && uv run python ../scripts/eval_answers.py judge             # asks first
    cd backend && uv run python ../scripts/eval_answers.py labels            # no calls
    cd backend && uv run python ../scripts/eval_answers.py metrics --labels <filled .csv>
    cd backend && uv run python ../scripts/eval_answers.py answer --set 6b --dry-run
    cd backend && uv run python ../scripts/eval_answers.py metrics --set 6b
    cd backend && uv run python ../scripts/eval_answers.py metrics --set old35

--set 6b (D-030b): the 36 Phase 6b dev questions only (dev_6b.jsonl through
tuning_questions()), one arm (k = 10, the current system), written to
eval/results/answers_dev6b_<date>.json. metrics --set 6b reports the deterministic
metrics only (cites gold evidence, retrieval finds, refusals, citations) for new36,
new32 (without the header-field ids) and header4. No judge on the 6b baseline.

metrics --set old35 (D-030b): the same deterministic metrics for the old 35 dev
questions from an existing answers_dev_<date>.json, k = 10 arm only, no calls. Files
written before `retrieval_finds` existed get it from their stored chunk ids, whose
texts are read from the database in the stored rank order.

answer: 35 dev questions x 2 arms (vector / small / collapse on, k = 10 and k = 20),
gemini answer model from ANSWER_MODEL. Question vectors come from the disk cache only:
no embedding call. The dry run sends NOTHING and prints cached vs new answer calls,
the answer ledger and the cap (new + 3 retry slack, 73 at most). Uncached calls are
paced at one per 5 s. Writes eval/results/answers_dev_<date>.json.

judge: Groq (JUDGE_MODEL) on the tasks built from the answers file. The dry run sends
nothing and prints the task counts, cached vs new, estimated tokens and the token
ledger (hard stop 150K per UTC day). --probe N sends only the first N new tasks (cap N,
retries included) and prints real token counts and the rate-limit headers. Writes
eval/results/judge_dev_<date>.json (or judge_probe_dev_<date>.json).

metrics: no calls. Every pre-registered metric for both arms, for all dev and without
the 10 seen questions, the judge-vs-human check and the k rule (app.evaluation.
answer_metrics). Writes eval/results/answer_metrics_dev_<date>.json.

labels: no calls. A seeded sample of 45 distinct judged claims (about half per arm) to
eval/labels/dev_claims_<date>.csv with a .key.json beside it; the judge's verdicts are
in neither file. metrics --labels reads the filled CSV for agreement and kappa; its
.key.json is the one beside it, or --key <path> when the filled CSV was renamed.

Only dev questions are loaded (tuning_questions). Exit codes: 0 = done; 1 = an error
or a failed check; 2 = cancelled or stopped (cap, budget, provider unavailable).
No key is ever printed.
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
from app.embedding.cache import CachedEmbedder, EmbeddingCache
from app.embedding.gemini import DEFAULT_DIMENSIONS, DEFAULT_MODEL
from app.evaluation.answer_eval import (
    ARMS,
    ARMS_6B,
    COLLAPSE,
    CONFIG,
    PACE_S,
    RETRY_SLACK,
    STRATEGY,
    add_retrieval_finds,
    answer_cap,
    chunk_hits,
    judge_tasks,
    plan_answers,
    run_answers,
)
from app.evaluation.answer_metrics import (
    compute,
    compute_6b,
    compute_old35,
    report_lines,
    report_lines_6b,
)
from app.evaluation.golden import DEV_6B_PATH, DEV_PATH, file_sha256, tuning_questions
from app.evaluation.groq import (
    JUDGE_MAX_OUTPUT_TOKENS,
    TOKENS_PER_MINUTE,
    GroqJudgeModel,
    TokenLedger,
    estimate_tokens,
    settings_key,
)
from app.evaluation.judge import run_task, task_prompt
from app.evaluation.labels import LabelError, judged_claims, read_sheet, sample, write_sheet
from app.evaluation.retrieval_eval import Hit, OfflineOnly, load_dev_questions, require_dev
from app.generation.cache import AnswerCache, CachedAnswerModel, cache_key
from app.generation.factory import gemini_answer_model
from app.generation.gemini import answer_budget
from app.generation.model import ModelError, ModelUnavailable

EXIT_OK, EXIT_FAILED, EXIT_STOPPED = 0, 1, 2
RESULTS = REPO_ROOT / "eval" / "results"
JUDGE_CACHE = REPO_ROOT / "data" / "cache" / "judge.sqlite"
LABELS = REPO_ROOT / "eval" / "labels"


def git_state() -> dict[str, Any]:
    def run(*cmd: str) -> str:
        return subprocess.run(cmd, cwd=REPO_ROOT, capture_output=True, text=True).stdout.strip()

    return {
        "commit": run("git", "rev-parse", "HEAD"),
        "dirty": bool(run("git", "status", "--porcelain")),
    }


def confirm(args: argparse.Namespace, what: str) -> bool:
    if args.yes:
        return True
    return input(f"Type 'yes' to send {what}: ").strip() == "yes"


def write(path: Path, report: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(report, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")


def existing_complete(path: Path) -> bool:
    if not path.exists():
        return False
    return bool(json.loads(path.read_text(encoding="utf-8"))["meta"].get("complete"))


# ---------------------------------------------------------------- answer


def question_set(which: str) -> tuple[list[Any], Path, tuple[tuple[str, int], ...], str]:
    """(questions, their file, arms, output stem) for the old dev set or the 6b set."""
    if which == "6b":
        return tuning_questions(DEV_6B_PATH), DEV_6B_PATH, ARMS_6B, "answers_dev6b"
    return load_dev_questions(), DEV_PATH, ARMS, "answers_dev"


def cmd_answer(args: argparse.Namespace, settings: Settings) -> int:
    questions, qfile, arms, stem = question_set(args.which)
    require_dev(questions)
    out = RESULTS / f"{stem}_{date.today().isoformat()}.json"
    model_id = settings.answer_model
    key = settings.gemini_api_key
    if not model_id or key is None or not key.get_secret_value().strip():
        print("ANSWER_MODEL and GEMINI_API_KEY must be set in backend/.env.")
        return EXIT_FAILED
    emb_cache, ans_cache = EmbeddingCache(), AnswerCache()
    ledger = answer_budget(settings.answer_ledger_path, settings.answer_daily_request_budget)
    try:
        model, raw = gemini_answer_model(settings, ans_cache, max_requests=0, budget=ledger)
        offline = CachedEmbedder(OfflineOnly(DEFAULT_MODEL, DEFAULT_DIMENSIONS), emb_cache)
        with psycopg.connect(settings.database_url, autocommit=True) as conn:
            try:
                planned = plan_answers(
                    conn, Embedder(offline), questions, ans_cache, model, arms=arms
                )
            except EmbeddingError as exc:
                print(f"FAILED: {exc}")
                return EXIT_FAILED
        new = sum(p.needs_call for p in planned)
        cap = answer_cap(new)
        print(
            f"Dev questions: {len(questions)} ({qfile.name} sha256 {file_sha256(qfile)[:16]}...); "
            f"query vectors from cache: hits {offline.hits}, misses {offline.misses}, "
            f"embedding calls 0."
        )
        print(f"Model {model_id}; {STRATEGY}/{CONFIG}, collapse={COLLAPSE}, min_similarity off.")
        for arm, k in arms:
            rows = [p for p in planned if p.arm == arm]
            no_chunks = sum(not p.retrieval.chunks for p in rows)
            new_arm = sum(p.needs_call for p in rows)
            cached = len(rows) - new_arm - no_chunks
            print(
                f"  {arm} (k={k}): {len(rows)} questions; cached {cached}, new {new_arm}, "
                f"no chunks (refused before the model) {no_chunks}"
            )
        print(
            f"Answer calls to send: {new}; request cap: {cap}"
            f"{f' ({new} + {RETRY_SLACK} retry slack)' if new else ''}; "
            f"pace 1 per {PACE_S:.0f} s (about {new * PACE_S / 60:.1f} min).\n"
            f"Answer ledger: {ledger.used_today()} of {ledger.limit} used, "
            f"{ledger.remaining()} left (quota day {ledger.quota_day()}, Pacific).\n"
            f"Output: {out.relative_to(REPO_ROOT)}"
            f"{' (EXISTS and complete: will refuse)' if existing_complete(out) else ''}"
        )
        if new > ledger.remaining():
            print("Not enough answer budget left today for this run.")
            return EXIT_STOPPED
        if args.dry_run:
            print("Dry run: nothing was sent.")
            return EXIT_OK
        if existing_complete(out):
            print(f"{out.name} exists and is complete; not overwritten.", file=sys.stderr)
            return EXIT_FAILED
        if cap and not confirm(args, f"up to {cap} answer request(s)"):
            print("Cancelled. Nothing was sent.")
            return EXIT_STOPPED
        raw.max_requests_per_run = cap
        done: list[dict[str, Any]] = []
        code, stop = EXIT_OK, None
        try:
            run_answers(planned, model, failed_attempts=lambda: raw.failed_attempts,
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
                "questions_file": qfile.name,
                "questions_sha256": file_sha256(qfile),
                "answer_model": model_id,
                "answer_settings": raw.settings_key(),
                "retrieval": {
                    "strategy": STRATEGY,
                    "config": CONFIG,
                    "collapse": COLLAPSE,
                    "arms": dict(arms),
                    "min_similarity": None,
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
            f"answer cache hits {model.hits}, misses {model.misses}.\n"
            f"Answer ledger now: {ledger.used_today()} of {ledger.limit} used.\n"
            f"Wrote {out.relative_to(REPO_ROOT)}"
        )
        if stop:
            print(f"Stopped: {stop}")
        return code
    finally:
        emb_cache.close()
        ans_cache.close()


# ---------------------------------------------------------------- judge


def latest_answers() -> Path | None:
    files = sorted(RESULTS.glob("answers_dev_*.json"))
    return files[-1] if files else None


def cmd_judge(args: argparse.Namespace, settings: Settings) -> int:
    questions = load_dev_questions()
    require_dev(questions)
    path = args.answers or latest_answers()
    if path is None or not path.exists():
        print("No answers file: run the answer step first.")
        return EXIT_FAILED
    answers = json.loads(path.read_text(encoding="utf-8"))
    if answers["meta"]["split"] != "dev" or not answers["meta"]["complete"]:
        print(f"{path.name} is not a complete dev answers file.")
        return EXIT_FAILED
    tasks = judge_tasks(answers["records"], questions)
    cache = AnswerCache(JUDGE_CACHE)
    ledger = TokenLedger(settings.judge_ledger_path, settings.judge_daily_token_budget)
    try:
        skey = settings_key()

        def is_new(t: Any) -> bool:
            system, prompt, _ = task_prompt(t)
            return cache.get(cache_key(settings.judge_model, skey, system, prompt)) is None

        new = [t for t in tasks if is_new(t)]
        est = sum(estimate_tokens(*task_prompt(t)[:2], JUDGE_MAX_OUTPUT_TOKENS) for t in new)
        faith = sum(t.task_id.endswith(":faith") for t in tasks)
        stamp = date.today().isoformat()
        limit = min(args.probe, len(new)) if args.probe else len(new)
        cap = limit if args.probe else (limit + RETRY_SLACK if limit else 0)
        out = RESULTS / (
            f"judge_probe_dev_{stamp}.json" if args.probe else f"judge_dev_{stamp}.json"
        )
        print(
            f"Answers: {path.relative_to(REPO_ROOT)}. Judge {settings.judge_model}.\n"
            f"Tasks: {len(tasks)} ({faith} faithfulness, {len(tasks) - faith} facts); "
            f"cached {len(tasks) - len(new)}, new {len(new)}.\n"
            f"Estimated tokens for the new tasks (upper bound: prompt chars / 3 + "
            f"{JUDGE_MAX_OUTPUT_TOKENS} output each): {est:,}.\n"
            f"Judge ledger: {ledger.used_today():,} of {ledger.limit:,} tokens used today "
            f"({ledger.day()}, UTC), {ledger.remaining():,} left.\n"
            f"This run sends at most {limit} task(s); request cap {cap}"
            f"{' (probe: retries count toward it)' if args.probe else ''}; "
            f"paced under {TOKENS_PER_MINUTE:,} tokens/min.\nOutput: {out.relative_to(REPO_ROOT)}"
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
        raw = GroqJudgeModel(
            key, model=settings.judge_model, ledger=ledger, max_requests_per_run=cap
        )
        model = CachedAnswerModel(raw, cache, raw.settings_key())
        todo = new[:limit] if args.probe else tasks
        rows: list[dict[str, Any]] = []
        code, stop = EXIT_OK, None
        for t in todo:
            try:
                row = run_task(model, t)
            except ModelUnavailable as exc:
                code, stop = EXIT_STOPPED, str(exc)
                break
            except ModelError as exc:
                code, stop = EXIT_FAILED, str(exc)
                break
            if args.probe:
                row["rate_limit_headers"] = dict(raw.last_rate_headers)
                row["usage"] = dict(raw.last_usage)
            rows.append(row)
        report = {
            "meta": {
                "date": stamp,
                "split": "dev",
                "probe": bool(args.probe),
                "complete": not args.probe and len(rows) == len(tasks),
                "stopped": stop,
                "git": git_state(),
                "answers_file": path.name,
                "judge_model": settings.judge_model,
                "judge_settings": raw.settings_key(),
                "requests_sent": raw.requests_sent,
                "tokens_reported": raw.tokens_reported,
                "cache": {"hits": model.hits, "misses": model.misses},
                "failed_attempts": [asdict(f) for f in raw.failed_attempts],
            },
            "rows": rows,
        }
        write(out, report)
        errors = sum("error" in r for r in rows)
        print(
            f"\nJudged {len(rows)}; requests sent {raw.requests_sent} (cap {cap}); "
            f"tokens reported {raw.tokens_reported:,}; reply format errors {errors}; "
            f"judge cache hits {model.hits}, misses {model.misses}.\n"
            f"Judge ledger now: {ledger.used_today():,} of {ledger.limit:,}.\n"
            f"Wrote {out.relative_to(REPO_ROOT)}"
        )
        if args.probe:
            for r in rows:
                print(f"  {r['task_id']}: in {r['tokens_in']}, out {r['tokens_out']}, "
                      f"finish {r['finish_reason']}, parsed {'error' not in r}")  # fmt: skip
            if rows:
                print(f"  rate-limit headers (last call): {rows[-1]['rate_limit_headers']}")
        if stop:
            print(f"Stopped: {stop}")
        return code
    finally:
        cache.close()
        ledger.close()


# ---------------------------------------------------------------- metrics


def latest(pattern: str) -> Path | None:
    files = sorted(RESULTS.glob(pattern))
    return files[-1] if files else None


def key_path(csv_path: Path) -> Path:
    return csv_path.with_suffix(".key.json")


def human_labels(args: argparse.Namespace) -> dict[str, str] | None:
    """Filled labels CSV -> claim key -> label; None when no labels were given."""
    if not args.labels:
        if args.key:
            raise LabelError("--key needs --labels")
        return None
    labels, blank = read_sheet(args.labels, args.key or key_path(args.labels))
    if blank:
        print(f"Labels: {len(blank)} row(s) still blank: {blank}")
    return labels or None


def load_pair(
    args: argparse.Namespace,
) -> tuple[Path, dict[str, Any], Path | None, dict[str, Any] | None] | None:
    """The complete dev answers file and its (non-probe) judge file, if any."""
    answers_path = args.answers or latest("answers_dev_*.json")
    if answers_path is None or not answers_path.exists():
        print("No answers file: run the answer step first.")
        return None
    answers = json.loads(answers_path.read_text(encoding="utf-8"))
    if answers["meta"]["split"] != "dev" or not answers["meta"]["complete"]:
        print(f"{answers_path.name} is not a complete dev answers file.")
        return None
    judge_path = args.judge or latest("judge_dev_*.json")
    if judge_path is None or not judge_path.exists():
        return answers_path, answers, None, None
    judge = json.loads(judge_path.read_text(encoding="utf-8"))
    if judge["meta"].get("probe") or judge["meta"]["answers_file"] != answers_path.name:
        print(f"{judge_path.name} is a probe or belongs to another answers file.")
        return None
    return answers_path, answers, judge_path, judge


def cmd_labels(args: argparse.Namespace) -> int:
    questions = load_dev_questions()
    require_dev(questions)
    pair = load_pair(args)
    if pair is None:
        return EXIT_FAILED
    answers_path, answers, judge_path, judge = pair
    if judge is None or judge_path is None:
        print("No judge file: the sample is drawn from judged claims; run the judge first.")
        return EXIT_FAILED
    items = judged_claims(answers["records"], judge["rows"])
    chosen = sample(items, args.n)
    out = args.out or LABELS / f"dev_claims_{date.today().isoformat()}.csv"
    meta = {
        "answers_file": answers_path.name,
        "judge_file": judge_path.name,
        "distinct_judged_claims": len(items),
        "judge_complete": judge["meta"]["complete"],
    }
    try:
        write_sheet(out, key_path(out), chosen, meta)
    except FileExistsError as exc:
        print(str(exc))
        return EXIT_FAILED
    per_arm = {a: sum(x.arm == a for x in chosen) for a in ("k10", "k20")}
    print(
        f"Distinct judged claims: {len(items)}; sampled {len(chosen)} {per_arm} "
        f"(seed 20261210).\nWrote {out} and {key_path(out).name}. The judge's verdicts are "
        f"not in either file. Fill the 'label' column with S, P or U (note is optional)."
    )
    return EXIT_OK


def cmd_metrics_6b(args: argparse.Namespace) -> int:
    if args.judge or args.labels or args.key:
        print("metrics --set 6b uses no judge and no labels (D-030b).")
        return EXIT_FAILED
    questions = tuning_questions(DEV_6B_PATH)
    path = args.answers or latest("answers_dev6b_*.json")
    if path is None or not path.exists():
        print("No 6b answers file: run answer --set 6b first.")
        return EXIT_FAILED
    answers = json.loads(path.read_text(encoding="utf-8"))
    meta = answers["meta"]
    if meta.get("set") != "6b" or not meta["complete"]:
        print(f"{path.name} is not a complete 6b answers file.")
        return EXIT_FAILED
    evidence = {q.id: [e.quote for e in q.evidence] for q in questions}
    arms = sorted({r["arm"] for r in answers["records"]})
    result = compute_6b(answers["records"], evidence, arms)
    print(f"Answers: {path.name} ({len(answers['records'])} records); no judge (D-030b).")
    for line in report_lines_6b(result):
        print(line)
    out = args.out or RESULTS / f"answer_metrics_dev6b_{date.today().isoformat()}.json"
    report = {
        "meta": {
            "date": date.today().isoformat(),
            "split": "dev",
            "set": "6b",
            "git": git_state(),
            "answers_file": path.name,
            "questions_sha256": file_sha256(DEV_6B_PATH),
            "definitions": "DECISIONS.md D-030b",
        },
        **result,
    }
    write(out, report)
    print(f"\nWrote {out}")
    return EXIT_OK


def db_chunk_hits(chunk_ids: list[str]) -> dict[str, Hit]:
    with psycopg.connect(get_settings().database_url, autocommit=True) as conn:
        return chunk_hits(conn, chunk_ids)


def cmd_metrics_old35(
    args: argparse.Namespace, lookup: Callable[[list[str]], dict[str, Hit]]
) -> int:
    if args.judge or args.labels or args.key:
        print("metrics --set old35 uses no judge and no labels (D-030b).")
        return EXIT_FAILED
    questions = load_dev_questions()
    require_dev(questions)
    path = args.answers or latest_answers()
    if path is None or not path.exists():
        print("No dev answers file.")
        return EXIT_FAILED
    answers = json.loads(path.read_text(encoding="utf-8"))
    meta = answers["meta"]
    if meta.get("set", "dev") != "dev" or not meta["complete"]:
        print(f"{path.name} is not a complete old-dev answers file.")
        return EXIT_FAILED
    records = [r for r in answers["records"] if r["arm"] == "k10"]
    if len(records) != len(questions):
        print(f"{path.name}: {len(records)} k10 records for {len(questions)} questions.")
        return EXIT_FAILED
    if any("retrieval_finds" not in r for r in records):
        ids = sorted({c for r in records for c in r["chunks"]})
        try:
            records = add_retrieval_finds(records, questions, lookup(ids))
        except LookupError as exc:
            print(f"Cannot compute retrieval finds: {exc}.")
            return EXIT_FAILED
        finds_source = "chunk texts read from the database by stored chunk id"
    else:
        finds_source = "stored in the answers file"
    evidence = {q.id: [e.quote for e in q.evidence] for q in questions}
    result = compute_old35(records, evidence)
    print(f"Answers: {path.name} (k10, {len(records)} records); no judge, 0 model calls "
          f"(D-030b). Retrieval finds: {finds_source}.")  # fmt: skip
    for line in report_lines_6b(result):
        print(line)
    out = args.out or RESULTS / f"answer_metrics_dev_old35_{date.today().isoformat()}.json"
    report = {
        "meta": {
            "date": date.today().isoformat(),
            "split": "dev",
            "set": "old35",
            "arm": "k10",
            "git": git_state(),
            "answers_file": path.name,
            "questions_sha256": file_sha256(DEV_PATH),
            "retrieval_finds_source": finds_source,
            "definitions": "DECISIONS.md D-030 (finds), D-030b (cites gold evidence)",
        },
        **result,
    }
    write(out, report)
    print(f"\nWrote {out}")
    return EXIT_OK


def cmd_metrics(args: argparse.Namespace) -> int:
    if args.which == "6b":
        return cmd_metrics_6b(args)
    if args.which == "old35":
        return cmd_metrics_old35(args, db_chunk_hits)
    questions = load_dev_questions()
    require_dev(questions)
    pair = load_pair(args)
    if pair is None:
        return EXIT_FAILED
    answers_path, answers, judge_path, judge = pair
    judge_rows: list[dict[str, Any]] = judge["rows"] if judge else []
    judge_meta: dict[str, Any] = judge["meta"] if judge else {}
    try:
        human = human_labels(args)
    except LabelError as exc:
        print(f"Labels file problem: {exc}")
        return EXIT_FAILED
    n_facts = {q.id: len(q.expected_facts) for q in questions}
    result = compute(answers["records"], judge_rows, n_facts, human)
    judged = judge_path.name if judge_rows and judge_path else "none (judge metrics missing)"
    print(
        f"Answers: {answers_path.name}; judge: {judged}; "
        f"human labels: {len(human) if human else 'none'}."
    )
    for line in report_lines(result):
        print(line)
    out = args.out or RESULTS / f"answer_metrics_dev_{date.today().isoformat()}.json"
    report = {
        "meta": {
            "date": date.today().isoformat(),
            "split": "dev",
            "git": git_state(),
            "answers_file": answers_path.name,
            "judge_file": judge_path.name if judge_rows and judge_path else None,
            "judge_complete": bool(judge_meta.get("complete")),
            "human_labels": len(human) if human else 0,
            "definitions": "DECISIONS.md D-030, pre-registration of the dev answer run",
        },
        **result,
    }
    write(out, report)
    print(f"\nWrote {out}")
    return EXIT_OK


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n\n")[0])
    sub = parser.add_subparsers(dest="step", required=True)
    a = sub.add_parser("answer")
    a.add_argument("--dry-run", action="store_true")
    a.add_argument("--yes", action="store_true")
    a.add_argument("--set", choices=("dev", "6b"), default="dev", dest="which")
    j = sub.add_parser("judge")
    j.add_argument("--answers", type=Path)
    j.add_argument("--dry-run", action="store_true")
    j.add_argument("--probe", type=int, default=0, help="send only the first N new tasks")
    j.add_argument("--yes", action="store_true")
    m = sub.add_parser("metrics")
    m.add_argument("--answers", type=Path)
    m.add_argument("--judge", type=Path)
    m.add_argument("--out", type=Path)
    m.add_argument("--labels", type=Path, help="the filled labels CSV (its .key.json beside it)")
    m.add_argument("--set", choices=("dev", "6b", "old35"), default="dev", dest="which")
    m.add_argument(
        "--key", type=Path, help="the sheet's .key.json, when the filled CSV has another name"
    )
    lab = sub.add_parser("labels")
    lab.add_argument("--answers", type=Path)
    lab.add_argument("--judge", type=Path)
    lab.add_argument("--n", type=int, default=45)
    lab.add_argument("--out", type=Path)
    args = parser.parse_args(argv)
    if args.step == "metrics":
        return cmd_metrics(args)
    if args.step == "labels":
        return cmd_labels(args)
    settings = get_settings()
    return cmd_answer(args, settings) if args.step == "answer" else cmd_judge(args, settings)


if __name__ == "__main__":
    raise SystemExit(main())
