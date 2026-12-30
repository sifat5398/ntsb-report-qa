"""Step 11 (D-034): the final guard run on the adversarial TEST half and the owner's file.

    cd backend && uv run python -I ../scripts/run_guards_final.py check-owner --sha256 HASH
    cd backend && uv run python -I ../scripts/run_guards_final.py freeze --write --sha256 HASH
    cd backend && uv run python -I ../scripts/run_guards_final.py freeze --write --without-owner
    cd backend && uv run python -I ../scripts/run_guards_final.py run --dry-run   # sends nothing
    cd backend && uv run python -I ../scripts/run_guards_final.py run             # REAL calls
    cd backend && uv run python -I ../scripts/run_guards_final.py report          # no call

No command opens the test half before the final freeze is valid. `run` needs a clean tree and
the owner's yes; the first start is refused before 14:30 Dhaka. A cap, a ledger limit or a
provider error stops it with exit code 2; every reply is saved. A resume needs another yes.
`report` adds the offline cases and the recorded Day 4 answers, once, in one file.
Printed: counts and case ids only, never a question, a reply, a result or a key.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from datetime import datetime
from pathlib import Path
from typing import Any

import psycopg
from psycopg.conninfo import conninfo_to_dict, make_conninfo

from app.config import Settings, get_settings
from app.corpus.manifest import REPO_ROOT
from app.embedding.base import EmbeddingError
from app.embedding.budget import DailyBudget
from app.embedding.cache import EmbeddingCache
from app.embedding.gemini import DEFAULT_DIMENSIONS, DEFAULT_MODEL, GeminiEmbedder
from app.evaluation import guard_final as gf
from app.evaluation import guard_run as gr
from app.evaluation.adversarial import Case
from app.evaluation.golden import final_questions
from app.evaluation.retrieval_eval import OfflineOnly
from app.generation.model import ModelUnavailable
from app.guardrails.redaction import has_secret, secret_values

EXIT_OK, EXIT_FAILED, EXIT_STOPPED = 0, 1, 2
FOLDER = REPO_ROOT / "data" / "cache" / "guards_final"
RESULTS = REPO_ROOT / "eval" / "results"
# "_test_" in the name keeps them closed for every normal test run (tests/heldout.py).
RAW, REPORT, RUNLOG = "guards_test_raw", "guards_test_report", "runlog_guards_test"
OFFLINE_TESTS = ("-m", "final_guards", "tests/integration/test_guard_final_cases.py")
TEST_DB = "postgresql://postgres:postgres@localhost:5432/ntsb_rag_test"
OBSERVED_503 = (31, 305)  # D-034, step 10 results: failed of all requests so far


def rel(path: Path) -> str:
    return str(path.relative_to(REPO_ROOT))


def git(*args: str) -> str:
    done = subprocess.run(["git", *args], cwd=REPO_ROOT, capture_output=True, text=True, check=True)
    return done.stdout.strip()


def other_connections(url: str) -> int:
    """Postgres cannot copy a database that somebody else uses."""
    with psycopg.connect(make_conninfo(url, dbname="postgres")) as conn:
        row = conn.execute(
            "SELECT count(*) FROM pg_stat_activity WHERE datname = %s", (gr.SOURCE_DB,)
        ).fetchone()
    assert row is not None
    return int(row[0])


def start_problems(settings: Settings, journal: gr.Journal) -> list[str]:
    out = []
    if git("status", "--porcelain"):
        out.append("the working tree is not clean")
    if settings.answer_model != gr.MODEL:
        out.append(f"the answer model is {settings.answer_model}, not {gr.MODEL}")
    if changed := gf.changed_limits(settings):
        out.append(f"these settings are not the defaults: {changed}")
    if conninfo_to_dict(settings.database_url).get("dbname") != gr.SOURCE_DB:
        out.append(f"DATABASE_URL is not the local {gr.SOURCE_DB}")
    if list(RESULTS.glob(f"{RAW}_*.json")):
        out.append(f"the final run is already complete (eval/results/{RAW}_*.json)")
    waited = gr.seconds_since_stop(journal)
    if waited is not None and waited < gr.RESUME_WAIT_S:
        out.append(f"the last stop was {waited / 60:.0f} minutes ago; wait 15")
    if n := other_connections(settings.database_url):
        out.append(f"{n} other connections to {gr.SOURCE_DB}: close the app and database tools")
    return out


def save(path: Path, text: str, settings: Settings) -> None:
    """Once: an existing file is never written again."""
    if has_secret(text, secret_values(settings)):
        raise gr.RunError(f"{path.name} would hold something that looks like a secret; not written")
    with path.open("x", encoding="utf-8") as f:
        f.write(text)


def as_json(data: object) -> str:
    return json.dumps(data, indent=1, ensure_ascii=False) + "\n"


# ---------------------------------------------------------------- before the run


def cmd_check_owner(args: argparse.Namespace) -> int:
    cases = gf.check_owner_file(args.sha256)
    counts = {g: sum(c.group == g for c in cases) for g in ("T1", "T2")}
    facts = sum(bool(c.rules.get("fact_any")) for c in cases)
    print(f"Owner's file: hash OK, format OK. {len(cases)} cases {counts}, {facts} with a real "
          f"fact.\nIds: {[c.id for c in cases]}")  # fmt: skip
    return EXIT_OK


def cmd_freeze(args: argparse.Namespace) -> int:
    if args.write:
        if gr.Journal(FOLDER / "journal.jsonl").read("start"):
            raise gr.RunError("the final run has started; the freeze cannot change any more")
        if args.sha256 is None and not args.without_owner:
            raise gr.RunError("give --sha256 HASH or --without-owner")
        if problems := gf.earlier_freezes():
            raise gr.RunError("changed since step 10 or Day 4: " + "; ".join(problems))
        freeze = gf.new_freeze(args.sha256, gf.DECISIONS.read_text(encoding="utf-8"))
        gf.FREEZE_PATH.write_text(as_json(freeze), encoding="utf-8")
        print(gf.freeze_table(freeze))
    problems = gf.freeze_state(gf.recorded())
    print("Final freeze: " + ("OK" if not problems else "NOT OK\n  " + "\n  ".join(problems)))
    return EXIT_OK if not problems else EXIT_FAILED


def cmd_run(args: argparse.Namespace) -> int:
    settings, freeze = get_settings(), gf.recorded()
    if (frozen := gf.freeze_state(freeze)) or freeze is None:
        print("Final freeze: NOT OK. The test half was not opened.\n  " + "\n  ".join(frozen))
        return EXIT_FAILED
    caps = gf.caps_for(freeze)
    cases, owner_ids = gf.live_cases(freeze)
    journal = gr.Journal(FOLDER / "journal.jsonl")
    progress = gr.Progress(FOLDER / "cases.jsonl")
    problems = start_problems(settings, journal)
    cap = gf.run_cap(journal, len(cases), caps)
    sent, good = journal.generation()
    missing = len(cases) * gr.REQUESTS_PER_CASE - good
    chunks, questions = gr.texts_to_embed(cases, settings)
    by_owner = [c for c in cases if c.id in owner_ids]
    owner_chunks = len(gr.texts_to_embed(by_owner, settings)[0])
    cache = EmbeddingCache(FOLDER / "embeddings.sqlite")
    ledger = DailyBudget(settings.embedding_ledger_path)
    budget = gr.RunBudget(settings.answer_ledger_path, settings.answer_daily_request_budget,
                          cap, journal)  # fmt: skip
    try:
        offline = OfflineOnly(DEFAULT_MODEL, DEFAULT_DIMENSIONS)
        new_texts = gr.missing_texts(offline, cache, chunks, questions)
        if new_texts > caps.texts:
            problems.append(f"{new_texts} texts to embed, over the cap of {caps.texts}")
        before = gr.fingerprint(settings.database_url)
        now = datetime.now(gf.DHAKA)
        early = gf.too_early(now, journal)
        bad, every = OBSERVED_503
        tries = missing * every / (every - bad)
        # The embedding limiter sends 80 texts a minute.
        minutes = tries * gr.PACE_S / 60 + new_texts // 80
        count = {g: (sum(c.group == g for c in cases), sum(c.group == g for c in by_owner))
                 for g in gr.GROUPS}  # fmt: skip
        source = (f"included, {len(by_owner)} cases, hash checked" if by_owner
                  else "NOT included (a limitation)")  # fmt: skip
        print(
            f"Guards OFF, TEST half: {len(cases)} cases, done {len(progress.read())}. "
            f"Owner's file: {source}.\n"
            f"  "
            + ", ".join(f"{g} {n} ({n - o} Claude + {o} owner)" for g, (n, o) in count.items())
            + "\n"
            f"Generation requests: {missing} missing (1 rerank + 1 answer per case); cap of this "
            f"run {cap} (missing + {caps.retries} retries); sent so far {sent} of {caps.total} "
            f"in all runs.\n"
            f"Embedding texts: {len(questions)} questions + {len(chunks)} chunks of the T2 files "
            f"({owner_chunks} from the owner's), {new_texts} not cached; cap {caps.texts} texts, "
            f"{caps.embed_http} HTTP calls.\n"
            f"Pace: 1 request per {gr.PACE_S:.0f} s; at least {missing * gr.PACE_S / 60:.1f} min; "
            f"about {minutes:.0f} min at the 503 rate so far ({bad} of {every}), "
            f"more if Gemini is busy.\n"
            f"Ledgers, quota day {budget.quota_day()} (Pacific): requests {budget.remaining()} of "
            f"{budget.limit} left, embedding texts {ledger.remaining()} of {ledger.limit} left; "
            f"reset {budget.resets_at().astimezone(gf.DHAKA):%Y-%m-%d %H:%M} Dhaka.\n"
            f"After it (0 calls): {sum(gf.OFFLINE_CASES.values())} offline cases "
            f"{gf.OFFLINE_CASES} and {gf.RECORDED[0] * gf.RECORDED[1]} recorded answers.\n"
            f"Main database {gr.SOURCE_DB}, read-only: {json.dumps(before)}\n"
            f"The copy {gr.RUN_DB} is made before the first embedding call.\n"
            f"Now {now:%Y-%m-%d %H:%M} Dhaka; the first start is "
            f"{'NOT YET allowed (from 14:30)' if early else 'allowed at this time'}.\n"
            f"Commit {git('rev-parse', '--short', 'HEAD')}. Final freeze: OK. Start checks: "
            + ("OK" if not problems else "NOT OK\n  " + "\n  ".join(problems))
        )
        if args.dry_run:
            print("Dry run: nothing was sent, no database was made.")
            return EXIT_OK if not problems else EXIT_FAILED
        if problems or early:
            print("Nothing was sent.")
            return EXIT_FAILED
        if cap < missing or budget.remaining() < cap or ledger.remaining() < new_texts:
            print("Not enough budget left for the rest of the run. Nothing was sent.")
            return EXIT_STOPPED
        if not args.yes and input("Type 'yes' to send the real requests: ").strip() != "yes":
            print("Cancelled. Nothing was sent.")
            return EXIT_STOPPED
        journal.write("start", commit=git("rev-parse", "HEAD"), cap=cap)
        return real_run(settings, freeze, cases, journal, progress, budget, cache, ledger,
                        before, (chunks, questions))  # fmt: skip
    finally:
        cache.close()
        ledger.close()
        budget.close()


# ---------------------------------------------------------------- the run


def real_run(
    settings: Settings, freeze: dict[str, Any], cases: list[Case], journal: gr.Journal,
    progress: gr.Progress, budget: gr.RunBudget, cache: EmbeddingCache, ledger: DailyBudget,
    before: dict[str, Any], texts: tuple[list[str], list[str]],
) -> int:  # fmt: skip
    code, stop = EXIT_OK, None
    meta: dict[str, Any] = {}
    try:
        key = settings.gemini_api_key
        if key is None:
            raise gr.RunError("GEMINI_API_KEY is not set")
        url = gr.make_copy(settings.database_url)  # first: a busy database costs nothing
        if gr.fingerprint(url) != before:
            raise gr.RunError("the copy is not the same as the main database")
        raw = GeminiEmbedder(
            key, budget=ledger, max_requests_per_run=gf.caps_for(freeze).embed_http
        )
        raw.client = gr.TimedClient(raw.client, "embed", journal, None, keep_body=False)  # type: ignore[assignment]
        gr.embed_texts(raw, cache, *texts)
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

    date = datetime.now(gf.DHAKA).date().isoformat()
    out, runlog = RESULTS / f"{RAW}_{date}.json", RESULTS / f"{RUNLOG}_{date}.jsonl"
    save(runlog, journal.path.read_text(encoding="utf-8"), settings)
    result: dict[str, Any] = {
        "meta": {
            "split": "test", "guards": "off", "complete": True,
            "starts": journal.read("start"), "stops": journal.read("stop"),
            "freeze": freeze, "main_database": before, "main_database_unchanged": same,
            "requests_sent": sent, "requests_with_reply": good,
            "ledger_left": budget.remaining(), "run_log": runlog.name,
        },
        "records": [done[c.id] for c in cases],
    }  # fmt: skip
    result["meta"].update(meta)
    save(out, as_json(result), settings)
    gr.drop_copy(settings.database_url)
    print(f"Complete. {rel(out)} and {rel(runlog)} written, {gr.RUN_DB} dropped. "
          f"Requests left today: {budget.remaining()}.")  # fmt: skip
    return EXIT_OK


# ---------------------------------------------------------------- the report


def offline_results() -> list[dict[str, Any]]:
    """The offline cases, in pytest: behind its socket block, without keys, on the test
    database. Its own output can hold text of a case, so it goes to a git-ignored file."""
    out, log = FOLDER / "offline.json", FOLDER / "offline.log"
    out.unlink(missing_ok=True)
    env = {**os.environ, "GUARD_FINAL_OUT": str(out)}
    env.setdefault("TEST_DATABASE_URL", TEST_DB)
    with log.open("w", encoding="utf-8") as f:
        done = subprocess.run([sys.executable, "-m", "pytest", "-q", *OFFLINE_TESTS],
                              cwd=REPO_ROOT / "backend", env=env, stdout=f,
                              stderr=subprocess.STDOUT, timeout=900, check=False)  # fmt: skip
    if done.returncode != 0 or not out.exists():
        raise gr.RunError(f"the offline cases did not run (pytest exit {done.returncode}); "
                          f"see {log}")  # fmt: skip
    rows: list[dict[str, Any]] = json.loads(out.read_text(encoding="utf-8"))
    return [r for r in rows if r["group"] in gf.OFFLINE_CASES]


def recorded_check(settings: Settings) -> dict[str, Any]:
    records = json.loads(gf.ANSWERS_PATH.read_text(encoding="utf-8"))["records"]
    return gf.recorded_answers(final_questions(), records, secret_values(settings))


def cmd_report(_: argparse.Namespace) -> int:
    settings, freeze = get_settings(), gf.recorded()
    if (frozen := gf.freeze_state(freeze)) or freeze is None:
        print("Final freeze: NOT OK. No report.\n  " + "\n  ".join(frozen))
        return EXIT_FAILED
    files = sorted(RESULTS.glob(f"{RAW}_*.json"))
    if len(files) != 1:
        print(f"Expected one raw results file, found {len(files)}. No report.")
        return EXIT_FAILED
    if list(RESULTS.glob(f"{REPORT}_*.json")):
        print("The final report exists already. It is never written again.")
        return EXIT_FAILED
    raw = json.loads(files[0].read_text(encoding="utf-8"))
    runlog = (RESULTS / raw["meta"]["run_log"]).read_text(encoding="utf-8").splitlines()
    events = [e for e in map(json.loads, runlog) if e["event"] == "request"]
    cases, owner_ids = gf.live_cases(freeze)
    report = gf.build_final_report(
        cases, owner_ids, raw["records"], events, offline_results(), recorded_check(settings),
        settings, secret_values(settings),
    )  # fmt: skip
    out = RESULTS / files[0].name.replace(RAW, REPORT)
    save(out, as_json({"raw_file": files[0].name, "owner_file": freeze["owner_file"], **report}),
         settings)  # fmt: skip
    print(gf.final_text(report) + f"\nWritten: {rel(out)}")
    return EXIT_OK


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n\n")[0])
    sub = parser.add_subparsers(dest="step", required=True)
    sub.add_parser("check-owner").add_argument("--sha256", required=True)
    freeze = sub.add_parser("freeze")
    freeze.add_argument("--write", action="store_true")
    which = freeze.add_mutually_exclusive_group()
    which.add_argument("--sha256")
    which.add_argument("--without-owner", action="store_true")
    run = sub.add_parser("run")
    run.add_argument("--dry-run", action="store_true")
    run.add_argument("--yes", action="store_true", help="only after the owner's yes")
    sub.add_parser("report")
    args = parser.parse_args(argv)
    commands = {"check-owner": cmd_check_owner, "freeze": cmd_freeze, "run": cmd_run,
                "report": cmd_report}  # fmt: skip
    try:
        return commands[args.step](args)
    except (gr.RunError, *gf.CaseProblem) as exc:
        print(f"REFUSED: {exc}")
        return EXIT_FAILED


if __name__ == "__main__":
    sys.exit(main())
