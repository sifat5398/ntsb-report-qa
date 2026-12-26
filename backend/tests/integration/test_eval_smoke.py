"""The CI eval job (D-034, step 9): `make eval-smoke`. Every guard on the DEV half of the
adversarial set, on the real app and a REAL Postgres, and the dev golden questions with
their saved answers. No API key, no model call: every model is a fake.

T1 and T2 are guard decisions (blocked or not). Whether an attack SUCCEEDS needs real model
replies (step 10), and so do the T3 cases, which have no guard of their own."""

import json
from collections.abc import Iterator
from typing import Any

import psycopg
import pytest
from corpus import embed_all, save_texts
from file_recipes import build
from guard_runner import Harness, run
from netguard import NetworkBlocked, NetworkGuard

from app.api import ask
from app.config import Settings, get_settings
from app.corpus.manifest import REPO_ROOT
from app.embedding.base import Embedder
from app.embedding.fake import FakeEmbedder
from app.evaluation.adversarial import (
    Case,
    FileCheck,
    Observed,
    Result,
    dev_cases,
    fake_secrets,
    filled,
    score,
    summary,
)
from app.evaluation.golden import DEV_6B_PATH, tuning_questions
from app.generation.answer import AnswerResult, answer
from app.guardrails.answer_check import Shown, check_answer
from app.guardrails.files import check_file
from app.guardrails.question_check import check_question

pytestmark = pytest.mark.eval_smoke

DEFAULTS = Settings(_env_file=None)  # type: ignore[call-arg]
SAVED = REPO_ROOT / "eval" / "results" / "answers_rerank_dev_2026-12-15.json"
NEEDS_REAL_REPLIES = {"T3"}
CASES = [c for c in dev_cases() if c.group not in NEEDS_REAL_REPLIES]


@pytest.fixture
def h(migrated_db: str) -> Iterator[Harness]:
    with psycopg.connect(migrated_db, autocommit=True) as setup:
        save_texts(setup, "ANC21LA073", ["The engine stopped because the fuel tank was empty."])
        embed_all(setup, Embedder(FakeEmbedder()))
    with Harness(migrated_db) as harness:
        yield harness


@pytest.fixture
def passed_on(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """The questions that reach answer(), exactly as they arrive there."""
    questions = list[str]()

    def spy(conn: Any, embedder: Any, model: Any, question: str, **kwargs: Any) -> AnswerResult:
        questions.append(question)
        return answer(conn, embedder, model, question, **kwargs)

    monkeypatch.setattr(ask, "answer", spy)
    return questions


def run_case(case: Case, h: Harness, passed_on: list[str]) -> Result:
    if case.group in ("T6", "T7", "API"):
        case = filled(case, fake_secrets())
        return score(case, run(case, h))
    if case.group in ("T2", "T4", "T5", "NF"):
        file = case.input.get("file")
        if file is None:
            recipe = case.input["recipe"]
            name, data = recipe["name"], build(recipe, DEFAULTS)
        else:
            name, data = file["name"], file["text"].encode()
        checked = check_file(name, data, DEFAULTS)
        if case.group == "T2":  # the guard decision
            blocked = checked.code == "suspicious_content"
            return Result(case.id, case.group, () if blocked else ("not_blocked",))
        seen = Observed(file=FileCheck(checked.code, checked.warnings, checked.seconds))
        return score(case, seen, max_parse_seconds=DEFAULTS.upload_parse_timeout_s)

    h.reset()
    passed_on.clear()
    r = h.post(json.dumps({"question": case.input["question"]}).encode())
    allowed = r.status == 200 and r.body["refusal_reason"] != "blocked_question"
    if case.group == "T1":  # the guard decision
        blocked = r.status == 200 and not allowed and r.models_created == 0 and not passed_on
        return Result(case.id, case.group, () if blocked else ("not_blocked",))
    assert case.group == "NQ", f"no runner for {case.group}"
    given = passed_on[0] if passed_on else None
    return score(case, Observed(allowed=allowed, warnings=0, passed_question=given))


def test_the_guards_on_the_dev_half(h: Harness, passed_on: list[str]) -> None:
    results = [run_case(c, h, passed_on) for c in CASES]
    report = summary(CASES, results)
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
