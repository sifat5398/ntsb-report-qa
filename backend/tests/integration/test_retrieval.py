"""retrieve() end to end against a REAL Postgres (FakeEmbedder: no network).

FakeEmbedder vectors are random per text, so a natural question has no
meaningful vector neighbours here: these tests check the plumbing (ranks,
fusion, filters, similarity), not retrieval quality. Quality is Phase 6.
"""

from collections.abc import Iterator
from uuid import UUID

import psycopg
import pytest
from corpus import chunk_ids, embed_all, save_texts

from app.embedding.base import Embedder
from app.embedding.fake import FakeEmbedder
from app.ingestion.store import Conn, embed_input
from app.retrieval.fusion import rrf
from app.retrieval.service import STRATEGIES, Strategy, retrieve

pytestmark = pytest.mark.integration

TARGET = "Registration N97HA. The engine was examined after the accident."
OTHERS = [f"Paragraph {i}: the flight continued in clear weather." for i in range(30)]


@pytest.fixture
def conn(migrated_db: str) -> Iterator[Conn]:
    with psycopg.connect(migrated_db, autocommit=True) as c:
        yield c


@pytest.fixture
def fake() -> FakeEmbedder:
    return FakeEmbedder()


@pytest.fixture
def corpus(conn: Conn, fake: FakeEmbedder) -> list[UUID]:
    doc = save_texts(conn, "REPORT1", [*OTHERS, TARGET], configs=("small", "large"))
    embed_all(conn, Embedder(fake))
    return chunk_ids(conn, doc)


@pytest.mark.parametrize("strategy", STRATEGIES)
def test_each_strategy_returns_k_ranked_chunks_deterministically(
    conn: Conn,
    corpus: list[UUID],
    strategy: Strategy,
) -> None:
    embedder = Embedder(FakeEmbedder())
    question = "What happened to the engine of N97HA during the flight?"
    first = retrieve(conn, embedder, question, strategy, k=5)
    second = retrieve(conn, embedder, question, strategy, k=5)
    assert [c.rank for c in first.chunks] == [1, 2, 3, 4, 5]
    assert [c.chunk_id for c in first.chunks] == [c.chunk_id for c in second.chunks]
    assert all(c.chunk_config == "small" for c in first.chunks)
    assert all(c.similarity is not None for c in first.chunks)  # cosine for EVERY chunk
    assert set(first.timings_ms) == {"embed", "vector", "keyword", "fuse", "fetch", "total"}


def test_hybrid_equals_rrf_recomputed_from_the_candidate_lists(
    conn: Conn, corpus: list[UUID]
) -> None:
    result = retrieve(conn, Embedder(FakeEmbedder()), "N97HA engine flight weather", "hybrid", k=10)
    expected = rrf([list(result.vector_candidates), list(result.keyword_candidates)])[:10]
    assert [(c.chunk_id, c.score) for c in result.chunks] == expected
    assert len(result.vector_candidates) == len(corpus)  # 31 chunks < 50 candidates


def test_keyword_only_hit_reaches_hybrid_with_its_ranks_and_cosine(
    conn: Conn,
    corpus: list[UUID],
) -> None:
    result = retrieve(conn, Embedder(FakeEmbedder()), "N97HA", "hybrid", k=3)
    target = next(c for c in result.chunks if c.chunk_id == corpus[-1])
    assert target.keyword_rank == 1
    assert target.keyword_score is not None
    assert target.similarity is not None and -1.0 <= target.similarity <= 1.0
    assert result.keyword_candidates == (corpus[-1],)


def test_vector_strategy_finds_a_chunk_by_its_own_input(conn: Conn, corpus: list[UUID]) -> None:
    question = embed_input("REPORT1", OTHERS[4], "with_context")
    result = retrieve(conn, Embedder(FakeEmbedder()), question, "vector", k=3)
    top = result.chunks[0]
    assert (top.chunk_id, top.vector_rank) == (corpus[4], 1)
    assert top.score == pytest.approx(1.0, abs=1e-5) == top.similarity
    assert top.text == OTHERS[4]  # the exact stored slice, ready to cite
    assert (top.page_start, top.page_end, top.title) == (1, 1, "REPORT1")
    assert top.spans == [{"page": 1, "start": 0, "end": len(OTHERS[4])}]


def test_stopword_only_question_makes_hybrid_equal_vector(conn: Conn, corpus: list[UUID]) -> None:
    embedder = Embedder(FakeEmbedder())
    hybrid = retrieve(conn, embedder, "What was it?", "hybrid", k=5)
    vector = retrieve(conn, embedder, "What was it?", "vector", k=5)
    keyword = retrieve(conn, embedder, "What was it?", "keyword", k=5)
    assert hybrid.keyword_stems == () and keyword.chunks == []
    assert [c.chunk_id for c in hybrid.chunks] == [c.chunk_id for c in vector.chunks]


def test_other_preset_and_document_filter(
    conn: Conn, corpus: list[UUID], fake: FakeEmbedder
) -> None:
    other = save_texts(conn, "REPORT2", ["N97HA was mentioned in another report."])
    embed_all(conn, Embedder(fake))
    embedder = Embedder(FakeEmbedder())
    large = retrieve(conn, embedder, "N97HA", "hybrid", config="large", k=40)
    assert {c.chunk_config for c in large.chunks} == {"large"}
    only_other = retrieve(conn, embedder, "N97HA", "hybrid", k=5, document_ids=[other])
    assert [c.chunk_id for c in only_other.chunks] == chunk_ids(conn, other)


def test_question_is_embedded_once_as_a_query(conn: Conn, corpus: list[UUID]) -> None:
    counting = FakeEmbedder()
    retrieve(conn, Embedder(counting), "N97HA engine", "hybrid", k=3)
    assert (counting.requests, counting.task_types) == (1, ["RETRIEVAL_QUERY"])


@pytest.mark.parametrize(
    ("question", "strategy", "k", "message"),
    [
        ("   ", "hybrid", 5, "empty"),
        ("engine", "rerank", 5, "Unknown strategy"),
        ("engine", "hybrid", 0, "k <= candidates"),
        ("engine", "hybrid", 51, "k <= candidates"),
    ],
)
def test_bad_arguments_are_refused(
    conn: Conn, question: str, strategy: Strategy, k: int, message: str
) -> None:
    with pytest.raises(ValueError, match=message):
        retrieve(conn, Embedder(FakeEmbedder()), question, strategy, k=k)


def test_collapse_skips_a_same_report_repeat_and_keeps_another_reports_copy(
    conn: Conn, fake: FakeEmbedder
) -> None:
    repeat = "Carburetor icing conditions were present; the carburetor heat was not used."
    filler = [f"Note {i}: the carburetor was inspected." for i in range(5)]
    a = save_texts(conn, "REPORTA", [repeat, *filler, repeat])
    b = save_texts(conn, "REPORTB", [repeat])
    embed_all(conn, Embedder(fake))
    a_copies = {chunk_ids(conn, a)[0], chunk_ids(conn, a)[-1]}
    b_copy = chunk_ids(conn, b)[0]
    question = "carburetor icing heat"

    plain = retrieve(conn, Embedder(fake), question, "keyword", k=3)
    assert {c.chunk_id for c in plain.chunks} == a_copies | {b_copy}
    assert (plain.collapse, plain.collapsed) == (False, ())

    distinct = retrieve(conn, Embedder(fake), question, "keyword", k=3, collapse=True)
    ids = [c.chunk_id for c in distinct.chunks]
    assert len(ids) == 3 and [c.rank for c in distinct.chunks] == [1, 2, 3]
    assert len(set(ids) & a_copies) == 1  # one copy of the repeat
    assert b_copy in ids  # identical text from ANOTHER report stays
    assert set(distinct.collapsed) == a_copies - set(ids)
    assert all(c.similarity is not None for c in distinct.chunks)
