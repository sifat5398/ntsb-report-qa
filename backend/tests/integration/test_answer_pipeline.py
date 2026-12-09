"""answer() end to end on a REAL Postgres, with FakeEmbedder and a fake answer
model (no network). These check the pipeline and its refusals, not the real
model's judgement: that is measured in Phase 6."""

import re
from collections.abc import Iterator
from uuid import uuid4

import psycopg
import pytest
from corpus import chunk_ids, embed_all, save_texts
from gen_fixtures import reply

from app.embedding.base import Embedder
from app.embedding.fake import FakeEmbedder
from app.generation.answer import REFUSAL_TEXT, answer
from app.generation.model import FakeAnswerModel
from app.ingestion.store import Conn

pytestmark = pytest.mark.integration

TARGET = "The pilot of N97HA reported that\nthe airplane accumulated ice during the descent."
OTHERS = [f"Paragraph {i}: the flight continued in clear weather." for i in range(12)]
EMBEDDER = Embedder(FakeEmbedder())


@pytest.fixture
def conn(migrated_db: str) -> Iterator[Conn]:
    with psycopg.connect(migrated_db, autocommit=True) as c:
        yield c


@pytest.fixture
def report(conn: Conn) -> list[object]:
    doc = save_texts(conn, "ANC21LA073", [*OTHERS, TARGET])
    embed_all(conn, EMBEDDER)
    return list(chunk_ids(conn, doc))


def label_of(prompt: str, phrase: str) -> str:
    """The source label whose block contains `phrase` (what a good model would cite)."""
    for match in re.finditer(r"<<<SOURCE (S\d+) (\w+)>>>(.*?)<<<END \1 \2>>>", prompt, re.S):
        if phrase in match.group(3):
            return match.group(1)
    raise AssertionError(f"{phrase!r} is in no source")


def test_answer_cites_the_right_chunk_and_page(conn: Conn, report: list[object]) -> None:
    quote = "the airplane accumulated ice during the descent"
    fake = FakeAnswerModel(
        lambda system, prompt: reply(
            ("Ice built up on the airplane.", [(label_of(prompt, quote), quote)])
        )
    )
    result = answer(conn, EMBEDDER, fake, "N97HA ice descent")
    assert not result.refused
    (citation,) = result.citations
    assert citation.chunk_id == report[-1]
    assert (citation.title, citation.page, citation.quote) == ("ANC21LA073", 1, quote)
    assert result.answer == "Ice built up on the airplane. [1]"
    assert result.retrieval.strategy == "hybrid" and result.retrieval.collapse is True
    assert set(result.timings_ms) >= {"retrieve", "generate", "total"}


def test_nothing_retrieved_refuses_without_a_model_call(conn: Conn, report: list[object]) -> None:
    fake = FakeAnswerModel(reply())
    result = answer(conn, EMBEDDER, fake, "N97HA ice", document_ids=[uuid4()])
    assert (result.refused, result.refusal_reason, result.answer) == (
        True,
        "no_chunks",
        REFUSAL_TEXT,
    )
    assert fake.calls == []


def test_low_evidence_refuses_without_a_model_call(conn: Conn, report: list[object]) -> None:
    fake = FakeAnswerModel(reply())
    result = answer(conn, EMBEDDER, fake, "N97HA ice", min_similarity=1.01)
    assert (result.refused, result.refusal_reason, fake.calls) == (True, "low_evidence", [])
    assert result.top_similarity is not None


def test_a_fake_quote_is_rejected(conn: Conn, report: list[object]) -> None:
    invented = "the airplane accumulated severe ice during the climb"
    fake = FakeAnswerModel(
        lambda system, prompt: reply(
            ("Ice built up.", [(label_of(prompt, "accumulated ice"), invented)])
        )
    )
    result = answer(conn, EMBEDDER, fake, "N97HA ice descent")
    assert (result.refused, result.refusal_reason, result.citations) == (
        True,
        "invalid_citation",
        [],
    )
    assert result.quote_failures[0].fuzzy_ratio is not None


def test_off_topic_question_is_refused(conn: Conn, report: list[object]) -> None:
    fake = FakeAnswerModel(reply(answerable=False))
    result = answer(conn, EMBEDDER, fake, "What's a good recipe for banana bread?")
    assert (result.refused, result.refusal_reason) == (True, "model_refused")
    assert len(fake.calls) == 1 and result.citations == []
