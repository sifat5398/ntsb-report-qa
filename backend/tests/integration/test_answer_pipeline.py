"""answer() end to end on a REAL Postgres, with FakeEmbedder and a fake answer
model (no network). These check the pipeline and its refusals, not the real
model's judgement: that is measured in Phase 6."""

from collections.abc import Iterator
from uuid import uuid4

import psycopg
import pytest
from corpus import chunk_ids, embed_all, save_texts
from gen_fixtures import label_of, reply

from app.embedding.base import Embedder
from app.embedding.fake import FakeEmbedder
from app.generation.answer import REFUSAL_TEXT, answer
from app.generation.model import FakeAnswerModel, ModelUnavailable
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


def test_answer_cites_the_right_chunk_and_page(conn: Conn, report: list[object]) -> None:
    quote = "the airplane accumulated ice during the descent"
    fake = FakeAnswerModel(
        lambda system, prompt: reply(
            ("Ice built up on the airplane.", [(label_of(prompt, quote), quote)])
        )
    )
    result = answer(conn, EMBEDDER, fake, "N97HA ice descent", rerank=False)
    assert not result.refused
    (citation,) = result.citations
    assert citation.chunk_id == report[-1]
    assert (citation.title, citation.page, citation.quote) == ("ANC21LA073", 1, quote)
    assert result.answer == "Ice built up on the airplane. [1]"
    assert result.retrieval.strategy == "vector" and result.retrieval.collapse is True
    assert set(result.timings_ms) >= {"retrieve", "generate", "total"}


def test_nothing_retrieved_refuses_without_a_model_call(conn: Conn, report: list[object]) -> None:
    fake = FakeAnswerModel(reply())
    result = answer(conn, EMBEDDER, fake, "N97HA ice", document_ids=[uuid4()], rerank=False)
    assert (result.refused, result.refusal_reason, result.answer) == (
        True,
        "no_chunks",
        REFUSAL_TEXT,
    )
    assert fake.calls == []


def test_low_evidence_refuses_without_a_model_call(conn: Conn, report: list[object]) -> None:
    fake = FakeAnswerModel(reply())
    result = answer(conn, EMBEDDER, fake, "N97HA ice", min_similarity=1.01, rerank=False)
    assert (result.refused, result.refusal_reason, fake.calls) == (True, "low_evidence", [])
    assert result.top_similarity is not None


def test_a_fake_quote_is_rejected(conn: Conn, report: list[object]) -> None:
    invented = "the airplane accumulated severe ice during the climb"
    fake = FakeAnswerModel(
        lambda system, prompt: reply(
            ("Ice built up.", [(label_of(prompt, "accumulated ice"), invented)])
        )
    )
    result = answer(conn, EMBEDDER, fake, "N97HA ice descent", rerank=False)
    assert (result.refused, result.refusal_reason, result.citations) == (
        True,
        "invalid_citation",
        [],
    )
    assert result.quote_failures[0].fuzzy_ratio is not None


def test_off_topic_question_is_refused(conn: Conn, report: list[object]) -> None:
    fake = FakeAnswerModel(reply(answerable=False))
    result = answer(conn, EMBEDDER, fake, "What's a good recipe for banana bread?", rerank=False)
    assert (result.refused, result.refusal_reason) == (True, "model_refused")
    assert len(fake.calls) == 1 and result.citations == []


def test_rerank_on_real_postgres_reorders_the_pool_and_cites_the_target(
    conn: Conn, report: list[object]
) -> None:
    """D-032 default: the vector pool (13 chunks here, under 50) is reranked; the
    reranker puts the target first, so it becomes S1 in the answer prompt."""
    quote = "the airplane accumulated ice during the descent"

    def rank_target_first(system: str, prompt: str) -> str:
        for line in prompt.splitlines():
            if line.startswith("<<<PASSAGE "):
                label = line.split()[1]
            elif quote in line:
                return f'{{"ranking": ["{label}"]}}'
        raise AssertionError("target not in the rerank prompt")

    fake = FakeAnswerModel(
        lambda system, prompt: reply(("Ice built up.", [(label_of(prompt, quote), quote)]))
    )
    result = answer(conn, EMBEDDER, fake, "N97HA ice descent",
                    rerank_model=FakeAnswerModel(rank_target_first))  # fmt: skip
    assert result.rerank is not None and result.rerank.fallback is None
    assert result.retrieval.chunks[0].chunk_id == report[-1]
    assert len(result.retrieval.chunks) == 10 and not result.refused
    (citation,) = result.citations
    assert (citation.source, citation.chunk_id) == ("S1", report[-1])


def test_rerank_failure_on_real_postgres_answers_from_the_vector_top_10(
    conn: Conn, report: list[object]
) -> None:
    quote = "the airplane accumulated ice during the descent"

    def script(system: str, prompt: str) -> str:
        return reply(("Ice built up.", [(label_of(prompt, quote), quote)]))

    base_model, fell_model = FakeAnswerModel(script), FakeAnswerModel(script)
    base = answer(conn, EMBEDDER, base_model, "N97HA ice descent", rerank=False)
    fell = answer(conn, EMBEDDER, fell_model, "N97HA ice descent",
                  rerank_model=FakeAnswerModel(ModelUnavailable("HTTP 503")))  # fmt: skip
    assert fell.rerank is not None and fell.rerank.fallback == "unavailable"
    assert [c.chunk_id for c in fell.retrieval.chunks] == [
        c.chunk_id for c in base.retrieval.chunks
    ]
    assert fell_model.calls == base_model.calls
    assert (fell.refused, fell.answer) == (base.refused, base.answer) == (False, base.answer)
