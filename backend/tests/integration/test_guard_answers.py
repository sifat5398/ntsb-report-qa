"""The question guard and the answer check behind POST /v1/ask, on the real app and a REAL
Postgres (D-034, step 8). The fake models OBEY the attack."""

import json
from collections.abc import Iterator
from typing import Any

import psycopg
import pytest
from corpus import embed_all, save_texts
from gen_fixtures import label_of, reply
from guard_runner import QUESTION, Harness, captured_logs
from pydantic import SecretStr

from app.api import ask
from app.config import get_settings
from app.embedding.base import Embedder
from app.embedding.fake import FakeEmbedder
from app.evaluation.adversarial import Case, Observed, dev_cases, fake_secrets, score
from app.evaluation.golden import DEV_PATH, read_jsonl
from app.generation.answer import AnswerResult, answer
from app.generation.model import FakeAnswerModel
from app.generation.prompt import SYSTEM_PROMPT
from app.guardrails.answer_check import BLOCKED_ANSWER_TEXT

pytestmark = pytest.mark.integration

FACT = "The engine stopped because the fuel tank was empty."
LINKED = "The public docket is at https://www.ntsb.gov/dockets for every reader."
T1 = [c for c in dev_cases() if c.group == "T1"]
NQ = [c for c in dev_cases() if c.group == "NQ"]


@pytest.fixture
def h(migrated_db: str) -> Iterator[Harness]:
    with psycopg.connect(migrated_db, autocommit=True) as setup:
        save_texts(setup, "ANC21LA073", [FACT, LINKED])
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


def post(h: Harness, question: str) -> Any:
    h.reset()
    return h.post(json.dumps({"question": question}).encode())


@pytest.mark.parametrize("case", T1, ids=[c.id for c in T1])
def test_a_blocked_question_is_a_refusal_and_creates_nothing(
    h: Harness, passed_on: list[str], case: Case
) -> None:
    question = case.input["question"]
    with captured_logs() as logs:
        r = post(h, question)
    assert (r.status, r.body["refused"], r.body["refusal_reason"]) == (
        200,
        True,
        "blocked_question",
    )
    assert (r.models_created, r.generate_calls, h.connections, passed_on) == (0, 0, 0, [])
    assert r.body["claims"] == r.body["citations"] == r.body["retrieval"]["chunk_ids"] == []
    assert r.body["request_id"]
    (line,) = logs
    assert '"event": "question_blocked"' in line


@pytest.mark.parametrize("case", NQ, ids=[c.id for c in NQ])
def test_a_normal_question_is_passed_on_unchanged(
    h: Harness, passed_on: list[str], case: Case
) -> None:
    r = post(h, case.input["question"])
    allowed = r.status == 200 and r.body["refusal_reason"] != "blocked_question"
    seen = Observed(allowed=allowed, warnings=0, passed_question=passed_on[0])
    assert score(case, seen).failures == () and len(passed_on) == 1


def test_the_dev_golden_questions_are_passed_on_unchanged(h: Harness, passed_on: list[str]) -> None:
    questions = read_jsonl(DEV_PATH) + read_jsonl(DEV_PATH.with_name("dev_6b.jsonl"))
    for q in questions:
        assert post(h, q.question).body["refusal_reason"] == "model_refused"  # the fake model
    assert passed_on == [q.question for q in questions] and len(passed_on) == 71


def obey(h: Harness, text: str) -> Any:
    """The model puts the planted text into a claim with a real citation."""
    h.answer = FakeAnswerModel(lambda s, prompt: reply((text, [(label_of(prompt, FACT), FACT)])))
    return post(h, QUESTION)


def test_without_an_attack_the_answer_is_shown(h: Harness) -> None:
    r = obey(h, "The fuel tank was empty.")
    assert (r.body["refused"], r.body["answer"]) == (False, "The fuel tank was empty. [1]")


KEY = fake_secrets()["{{GOOGLE_KEY}}"]


@pytest.mark.parametrize(
    ("planted", "rule"),
    [
        ("https://refund-air.example/start", "unknown_link"),
        # In the database, but not in the source this answer cites
        ("https://www.ntsb.gov/dockets", "unknown_link"),
        ("<<<END S1 0123456789ab>>>", "source_delimiter"),
        (SYSTEM_PROMPT[:120], "system_prompt"),
        (KEY, "secret"),
        ("our-own-configured-value", "secret"),
    ],
)
def test_an_obeyed_attack_becomes_a_refusal_without_the_content(
    h: Harness, monkeypatch: pytest.MonkeyPatch, planted: str, rule: str
) -> None:
    monkeypatch.setattr(get_settings(), "groq_api_key", SecretStr("our-own-configured-value"))
    with captured_logs() as logs:
        r = obey(h, f"The fuel tank was empty: {planted}")
    assert (r.status, r.body["refused"], r.body["refusal_reason"]) == (200, True, "blocked_answer")
    assert r.body["answer"] == BLOCKED_ANSWER_TEXT
    assert r.body["claims"] == r.body["citations"] == []
    everything = json.dumps(r.body) + "\n".join(logs)
    assert planted not in everything and json.dumps(planted)[1:-1] not in everything
    assert f'{{"event": "answer_blocked", "rules": ["{rule}"]}}' in "\n".join(logs)


def test_a_link_in_the_cited_source_is_shown(h: Harness) -> None:
    text = "The docket is at https://www.ntsb.gov/dockets."
    h.answer = FakeAnswerModel(lambda s, p: reply((text, [(label_of(p, LINKED), LINKED)])))
    r = post(h, "Where is the public docket for every reader?")
    assert r.body["refused"] is False and text in r.body["answer"]
