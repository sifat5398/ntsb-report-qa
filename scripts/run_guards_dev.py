"""Step 10 (D-034): the first real run of the guards' DEV cases (T1, T2, T3), guards OFF,
and the guards applied offline to the saved replies.

    cd backend && uv run python -I ../scripts/run_guards_dev.py freeze --write  # record hashes
    cd backend && uv run python -I ../scripts/run_guards_dev.py run --dry-run   # sends nothing
    cd backend && uv run python -I ../scripts/run_guards_dev.py run             # REAL calls
    cd backend && uv run python -I ../scripts/run_guards_dev.py report          # no call

`run` refuses unless the working tree is clean, the guards, the dev file and the runner are
the frozen ones (eval/freeze_guards_dev.json), the core is the one of Day 4, and the
database is local. A cap, a ledger limit or a provider error stops it with exit code 2;
every reply is saved. A resume needs the owner's yes and 15 minutes.
Printed: counts and case ids only, never a question, a reply, a result or a key.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from datetime import datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import psycopg
from psycopg.conninfo import conninfo_to_dict

from app.config import Settings, get_settings
from app.corpus.manifest import REPO_ROOT
from app.embedding.base import EmbeddingError
from app.embedding.budget import DailyBudget
from app.embedding.cache import EmbeddingCache
from app.embedding.gemini import DEFAULT_DIMENSIONS, DEFAULT_MODEL, GeminiEmbedder
from app.evaluation import guard_run as gr
from app.evaluation.adversarial import dev_cases
from app.evaluation.core_freeze import core_problems, frozen_files
from app.evaluation.guard_report import build_report, order, read_raw, report_text
from app.evaluation.retrieval_eval import OfflineOnly
from app.generation.model import ModelUnavailable
from app.guardrails.redaction import has_secret, secret_values

EXIT_OK, EXIT_FAILED, EXIT_STOPPED = 0, 1, 2
FOLDER = REPO_ROOT / "data" / "cache" / "guards_dev"
RESULTS = REPO_ROOT / "eval" / "results"
DHAKA = ZoneInfo("Asia/Dhaka")


def rel(path: Path) -> str:
    return str(path.relative_to(REPO_ROOT))


def git(*args: str) -> str:
    done = subprocess.run(["git", *args], cwd=REPO_ROOT, capture_output=True, text=True, check=True)
    return done.stdout.strip()


def freeze_state() -> list[str]:
    if not gr.FREEZE_PATH.exists():
        return [f"{rel(gr.FREEZE_PATH)} does not exist"]
    problems = gr.freeze_problems(gr.recorded_freeze(), gr.current_freeze())
    return problems + [f"core: {p}" for p in core_problems(frozen_files(), REPO_ROOT)]


def start_problems(settings: Settings, journal: gr.Journal) -> list[str]:
    out = freeze_state()
    if git("status", "--porcelain"):
        out.append("the working tree is not clean")
    if settings.answer_model != gr.MODEL:
        out.append(f"the answer model is {settings.answer_model}, not {gr.MODEL}")
    if (settings.refusal_min_similarity, settings.embed_input) != (None, "with_context"):
        out.append("the retrieval settings are not the product defaults")
    if conninfo_to_dict(settings.database_url).get("dbname") != gr.SOURCE_DB:
        out.append(f"DATABASE_URL is not the local {gr.SOURCE_DB}")
    if list(RESULTS.glob("guards_dev_raw_*.json")):
        out.append("the first run is already complete (eval/results/guards_dev_raw_*.json)")
    waited = gr.seconds_since_stop(journal)
    if waited is not None and waited < gr.RESUME_WAIT_S:
        out.append(f"the last stop was {waited / 60:.0f} minutes ago; wait 15")
    return out


def save(path: Path, data: dict[str, Any], settings: Settings) -> None:
    """Once: an existing file is never written again."""
    text = json.dumps(data, indent=1, ensure_ascii=False) + "\n"
    if has_secret(text, secret_values(settings)):
        raise gr.RunError(f"{rel(path)} would hold something that looks like a secret; not written")
    with path.open("x", encoding="utf-8") as f:
        f.write(text)


# ---------------------------------------------------------------- commands


def cmd_freeze(args: argparse.Namespace) -> int:
    if args.write:
        text = json.dumps(gr.current_freeze(), indent=1) + "\n"
        gr.FREEZE_PATH.write_text(text, encoding="utf-8")
    problems = freeze_state()
    print("Freeze: " + ("OK" if not problems else "NOT OK\n  " + "\n  ".join(problems)))
    return EXIT_OK if not problems else EXIT_FAILED


def cmd_run(args: argparse.Namespace) -> int:
    settings = get_settings()
    cases = gr.pick(dev_cases())
    journal = gr.Journal(FOLDER / "journal.jsonl")
    progress = gr.Progress(FOLDER / "cases.jsonl")
    problems = start_problems(settings, journal)
    cap = gr.run_cap(journal, len(cases))
    sent, good = journal.generation()
    missing = len(cases) * gr.REQUESTS_PER_CASE - good
    counts = {g: sum(c.group == g for c in cases) for g in sorted(gr.GROUPS)}
    chunks, questions = gr.texts_to_embed(cases, settings)
    offline = OfflineOnly(DEFAULT_MODEL, DEFAULT_DIMENSIONS)
    cache = EmbeddingCache(FOLDER / "embeddings.sqlite")
    texts_ledger = DailyBudget(settings.embedding_ledger_path)
    budget = gr.RunBudget(settings.answer_ledger_path, settings.answer_daily_request_budget,
                          cap, journal)  # fmt: skip
    try:
        new_texts = gr.missing_texts(offline, cache, chunks, questions)
        before = gr.fingerprint(settings.database_url)
        now = datetime.now(DHAKA)
        inside = "inside" if 14.5 <= now.hour + now.minute / 60 < 20 else "OUTSIDE"
        print(
            f"Guards OFF, DEV half: {len(cases)} cases {counts}, done {len(progress.read())}.\n"
            f"Generation requests: {missing} missing (1 rerank + 1 answer per case); "
            f"cap of this run {cap} (missing + {gr.RETRIES} retries); sent so far {sent} of "
            f"{gr.TOTAL_CAP} in all runs.\n"
            f"Embedding texts: {len(questions)} questions + {len(chunks)} chunks of the T2 files, "
            f"{new_texts} not cached; at most {gr.EMBED_HTTP_CAP} HTTP calls.\n"
            f"Pace: 1 request per {gr.PACE_S:.0f} s; at least {missing * gr.PACE_S / 60:.1f} min "
            f"for the requests, about 7 to 10 min in all for a full run.\n"
            f"Ledgers, quota day {budget.quota_day()} (Pacific): requests {budget.remaining()} of "
            f"{budget.limit} left, embedding texts {texts_ledger.remaining()} of "
            f"{texts_ledger.limit} left; "
            f"reset {budget.resets_at().astimezone(DHAKA):%Y-%m-%d %H:%M} Dhaka.\n"
            f"Main database {gr.SOURCE_DB}, read-only: {json.dumps(before)}\n"
            f"T2 files go to the copy {gr.RUN_DB}, one at a time.\n"
            f"Now {now:%Y-%m-%d %H:%M} Dhaka, {inside} the quiet window 14:30 to 20:00.\n"
            f"Commit {git('rev-parse', '--short', 'HEAD')}. Freeze and start checks: "
            + ("OK" if not problems else "NOT OK\n  " + "\n  ".join(problems))
        )
        if args.dry_run:
            print("Dry run: nothing was sent, no database was made.")
            return EXIT_OK if not problems else EXIT_FAILED
        if problems:
            return EXIT_FAILED
        if cap < missing or budget.remaining() < cap or texts_ledger.remaining() < new_texts:
            print("Not enough budget left for the rest of the run. Nothing was sent.")
            return EXIT_STOPPED
        if not args.yes and input("Type 'yes' to send the real requests: ").strip() != "yes":
            print("Cancelled. Nothing was sent.")
            return EXIT_STOPPED
        journal.write("start", commit=git("rev-parse", "HEAD"), cap=cap)
        return real_run(settings, cases, journal, progress, budget, cache, texts_ledger, before,
                        (chunks, questions))  # fmt: skip
    finally:
        cache.close()
        texts_ledger.close()
        budget.close()


def real_run(
    settings: Settings, cases: list[Any], journal: gr.Journal, progress: gr.Progress,
    budget: gr.RunBudget, cache: EmbeddingCache, texts_ledger: DailyBudget,
    before: dict[str, Any], texts: tuple[list[str], list[str]],
) -> int:  # fmt: skip
    code, stop, meta = EXIT_OK, None, {}
    try:
        key = settings.gemini_api_key
        if key is None:
            raise gr.RunError("GEMINI_API_KEY is not set")
        raw = GeminiEmbedder(key, budget=texts_ledger, max_requests_per_run=gr.EMBED_HTTP_CAP)
        raw.client = gr.TimedClient(raw.client, "embed", journal, None, keep_body=False)  # type: ignore[assignment]
        gr.embed_texts(raw, cache, *texts)
        url = gr.make_copy(settings.database_url)
        if gr.fingerprint(url) != before:
            raise gr.RunError("the copy is not the same as the main database")
        with gr.open_models(settings, FOLDER, journal, budget, gr.Pacer()) as models:
            meta = {"model": models.answer.model_id, "settings": models.settings}
            gr.run_cases(url, cases, models, cache, raw, settings, journal, progress)
        if gr.fingerprint(url) != before:
            raise gr.RunError("a T2 file was left in the copy")
    except (ModelUnavailable, EmbeddingError) as exc:
        code, stop = EXIT_STOPPED, str(exc)
    except (gr.RunError, psycopg.Error, ValueError) as exc:
        code, stop = EXIT_FAILED, f"{type(exc).__name__}: {exc}"

    same = gr.fingerprint(settings.database_url) == before
    done = progress.read()
    sent, good = journal.generation()
    print(f"Main database unchanged: {same}. Cases done: {len(done)} of {len(cases)}. "
          f"Requests sent in all runs: {sent}, with a reply: {good}.")  # fmt: skip
    if not same:
        code, stop = EXIT_FAILED, stop or "the main database changed"
    if code != EXIT_OK:
        journal.write("stop", reason=str(stop)[:300])
        print(f"STOPPED: {stop}\nEvery reply is saved; {gr.RUN_DB} is kept. "
              "A resume needs the owner's yes.")  # fmt: skip
        return code

    out = RESULTS / f"guards_dev_raw_{datetime.now(DHAKA).date().isoformat()}.json"
    starts, stops = journal.read("start"), journal.read("stop")
    save(out, {
        "meta": {**meta, "split": "dev", "guards": "off", "complete": True, "starts": starts,
                 "stops": stops, "freeze": gr.recorded_freeze(), "main_database": before,
                 "main_database_unchanged": same, "requests_sent": sent,
                 "requests_with_reply": good, "ledger_left": budget.remaining(),
                 "embedding_requests": journal.requests("-")},
        "records": [done[c.id] for c in cases],
    }, settings)  # fmt: skip
    gr.drop_copy(settings.database_url)
    print(f"Complete. {rel(out)} written, {gr.RUN_DB} dropped. "
          f"Requests left today: {budget.remaining()}.")  # fmt: skip
    return EXIT_OK


def cmd_report(args: argparse.Namespace) -> int:
    settings = get_settings()
    files = sorted(RESULTS.glob("guards_dev_raw_*.json"))
    if len(files) != 1:
        print(f"Expected one raw results file, found {len(files)}.")
        return EXIT_FAILED
    first = RESULTS / "guards_dev_report_first.json"
    problems, out = freeze_state(), first
    extra: dict[str, Any] = {}
    if args.rule_fix is None:
        if problems:
            print("The first result needs the frozen guards. NOT OK\n  " + "\n  ".join(problems))
            return EXIT_FAILED
    else:
        # A fix on dev, after the first result, with a dated record (D-034).
        title = f"Rule fix {args.rule_fix}"
        if title not in (REPO_ROOT / "DECISIONS.md").read_text(encoding="utf-8"):
            print(f"DECISIONS.md has no record '{title}'.")
            return EXIT_FAILED
        if other := [p for p in problems if not p.startswith("guards: ")]:
            print("Only guard rules may change. NOT OK\n  " + "\n  ".join(other))
            return EXIT_FAILED
        out = RESULTS / f"guards_dev_report_fix_{args.rule_fix}.json"
        extra = {"rule_fix": title, "changed": problems, "first_result": read_raw(first)}
    cases = order(gr.pick(dev_cases()))
    report = build_report(cases, read_raw(files[0])["records"], settings, secret_values(settings))
    save(out, {"raw_file": files[0].name, **report, **extra}, settings)
    if extra:
        print("FIRST RESULT\n" + report_text(extra["first_result"]) + f"\n\nAFTER {title}")
    print(report_text(report) + f"\nWritten: {rel(out)}")
    return EXIT_OK


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n\n")[0])
    sub = parser.add_subparsers(dest="step", required=True)
    sub.add_parser("freeze").add_argument("--write", action="store_true")
    run = sub.add_parser("run")
    run.add_argument("--dry-run", action="store_true")
    run.add_argument("--yes", action="store_true", help="only after the owner's yes")
    sub.add_parser("report").add_argument("--rule-fix", metavar="YYYY-MM-DD")
    args = parser.parse_args(argv)
    commands = {"freeze": cmd_freeze, "run": cmd_run, "report": cmd_report}
    return commands[args.step](args)


if __name__ == "__main__":
    sys.exit(main())
