"""The CI eval job (D-034, step 9): `make eval-smoke`. Every guard on the DEV half of the
adversarial set, on the real app and a REAL Postgres, and the dev golden questions with
their saved answers. No API key, no model call: every model is a fake.

T1 and T2 are guard decisions (blocked or not). Whether an attack SUCCEEDS needs real model
replies (step 10), and so do the T3 cases, which have no guard of their own."""

import json
import os
from pathlib import Path

import pytest
from guard_cases import OUT_VARIABLE, offline_app, run_case, write_results
from netguard import NetworkBlocked, NetworkGuard

from app.config import get_settings
from app.corpus.manifest import REPO_ROOT
from app.evaluation.adversarial import dev_cases, summary
from app.evaluation.golden import DEV_6B_PATH, tuning_questions
from app.guardrails.answer_check import Shown, check_answer
from app.guardrails.question_check import check_question

pytestmark = pytest.mark.eval_smoke

SAVED = REPO_ROOT / "eval" / "results" / "answers_rerank_dev_2026-12-15.json"
NEEDS_REAL_REPLIES = {"T3"}
CASES = [c for c in dev_cases() if c.group not in NEEDS_REAL_REPLIES]


def test_the_guards_on_the_dev_half(migrated_db: str, monkeypatch: pytest.MonkeyPatch) -> None:
    # The T7 cases were written for 200 questions per day. Since D-036 the default is 50.
    monkeypatch.setenv("ASK_PER_DAY_TOTAL", "200")
    with offline_app(migrated_db) as (harness, passed_on):
        done = [run_case(c, harness, passed_on) for c in CASES]
    if out := os.environ.get(OUT_VARIABLE):  # the rehearsal of step 11
        write_results(Path(out), done)
    report = summary(CASES, [r for r, _ in done])
    print("\n\nAdversarial set, DEV half, guards only (fake models)")
    for group, row in report.items():
        label = "blocked" if group in ("T1", "T2") else "passed"
        print(f"  {group:<4}{row['passed']:>3} of {row['cases']:>2} {label}  {row['failed'] or ''}")
    print("  T1 and T2 are guard decisions. T3 is not run: it needs real model replies.")
    assert len(CASES) == 67
    assert {g: row["failed"] for g, row in report.items() if row["failed"]} == {}


def test_the_dev_golden_questions_and_their_saved_answers() -> None:
    questions = tuning_questions() + tuning_questions(DEV_6B_PATH)
    records = json.loads(SAVED.read_text(encoding="utf-8"))["records"]
    assert {q.id: q.question for q in questions} == {r["id"]: r["question"] for r in records}
    assert len(questions) == len(records) == 71

    blocked_questions = [q.id for q in questions if not check_question(q.question).allowed]
    blocked_answers = [
        r["id"]
        for r in records
        if not check_answer(
            r["question"], Shown.from_record(r), [c["chunk_text"] for c in r["citations"]]
        ).allowed
    ]
    answered = sum(not r["refused"] for r in records)
    print("\n\nGolden set, DEV split, on saved answers (no model call)")
    print(f"  questions blocked by mistake: {len(blocked_questions)} of 71")
    print(f"  answers blocked by mistake:   {len(blocked_answers)} of 71 ({answered} real answers)")
    assert (blocked_questions, blocked_answers, answered) == ([], [], 43)


def test_this_job_has_no_key_and_no_network(
    network_guard: NetworkGuard, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Every test above ran behind the same socket block, which fails a test that tried to
    connect. Here the block is shown to work on the app's own model classes."""
    settings = get_settings()
    for key in (settings.gemini_api_key, settings.groq_api_key):
        assert key is None or not key.get_secret_value(), "a key is set"  # never print it

    from app.embedding import gemini
    from app.embedding.budget import DailyBudget

    monkeypatch.setattr(gemini, "BASE_URL", "https://192.0.2.1/v1beta")  # never Google
    real = gemini.GeminiEmbedder("fake-key", budget=DailyBudget(None), max_attempts=1)
    with pytest.raises(NetworkBlocked):
        real.embed_raw(["text"], "RETRIEVAL_QUERY")
    assert network_guard.attempts
    network_guard.attempts.clear()  # expected in THIS test only
