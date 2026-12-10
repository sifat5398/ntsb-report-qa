"""The dev retrieval measurement end to end against a REAL Postgres (D-030).
FakeEmbedder vectors: this checks the plumbing (12 runs, zero calls, the shared
top cosine, step 0), not retrieval quality."""

from collections.abc import Iterator
from pathlib import Path

import psycopg
import pytest
from corpus import chunks_of

from app.embedding.base import Embedder, EmbeddingError
from app.embedding.cache import CachedEmbedder, EmbeddingCache
from app.embedding.fake import FakeEmbedder
from app.evaluation.golden import Evidence, GoldenQuestion
from app.evaluation.retrieval_eval import OfflineOnly, db_retriever, measure, readiness_problems
from app.ingestion.store import Conn, NewDocument, embed_pending, save_document

pytestmark = pytest.mark.integration

TARGET = "Registration N97HA. The engine was examined after the accident and showed no fault."
OTHERS = [f"Paragraph {i}: the flight continued in clear weather." for i in range(20)]
QUESTION = "What did the examination of the N97HA engine show?"
MODEL_ID = "fake-embedding@768"


@pytest.fixture
def conn(migrated_db: str) -> Iterator[Conn]:
    with psycopg.connect(migrated_db, autocommit=True) as c:
        for name, texts in (("AAA10FA001", [*OTHERS, TARGET]), ("BBB11LA002", OTHERS)):
            doc = NewDocument(
                title=name, content_hash=f"h-{name}", page_count=1, accident_number=name
            )
            save_document(c, doc, {cfg: chunks_of(texts, "Analysis") for cfg in ("small", "large")})
        embed_pending(c, Embedder(FakeEmbedder()), "with_context")
        yield c


def question(qid: str = "G001", text: str = QUESTION) -> GoldenQuestion:
    return GoldenQuestion(
        qid, "dev", "single", text, expected_reports=("AAA10FA001",),
        evidence=(Evidence("AAA10FA001", TARGET),), expected_facts=("No fault.",),
        author="claude", checked_by="t",
    )  # fmt: skip


def offline(tmp_path: Path, *cached: str) -> CachedEmbedder:
    cache = EmbeddingCache(tmp_path / "cache.sqlite")
    CachedEmbedder(FakeEmbedder(), cache).embed_raw(list(cached), "RETRIEVAL_QUERY")
    return CachedEmbedder(OfflineOnly("fake-embedding", 768), cache)


def test_twelve_runs_from_the_cache_with_zero_calls(conn: Conn, tmp_path: Path) -> None:
    raw = offline(tmp_path, QUESTION)
    runs = measure([question()], db_retriever(conn, Embedder(raw)))
    assert len(runs) == 12 and raw.misses == 0
    by = {r["run"]: r["questions"][0] for r in runs}
    for preset in ("small", "large"):
        cosines = {row["top_cosine"] for name, row in by.items() if f"/{preset}/" in name}
        assert len(cosines) == 1 and None not in cosines  # one number per preset
    for collapse in ("off", "on"):
        row = by[f"keyword/small/collapse_{collapse}"]
        assert row["quote_ranks"] == [1] and row["rr"] == 1.0  # only TARGET has "N97HA"
    for name, row in by.items():
        # Keyword search returns only chunks holding the keywords: here just TARGET.
        assert len(row["top10"]) == (1 if name.startswith("keyword/") else 10), name
    assert by["vector/large/collapse_off"]["chars@10"] > 0


def test_a_cache_miss_stops_the_run(conn: Conn, tmp_path: Path) -> None:
    raw = offline(tmp_path)  # nothing cached
    with pytest.raises(EmbeddingError, match="no API calls"):
        measure([question()], db_retriever(conn, Embedder(raw)))


def test_step_0_passes_only_when_every_chunk_is_embedded_in_this_mode(conn: Conn) -> None:
    assert readiness_problems(conn, MODEL_ID, "with_context") == []
    assert readiness_problems(conn, MODEL_ID, "text_only") != []
    conn.execute(
        "UPDATE chunks SET embed_hash = 'x' WHERE chunk_index = 0 AND chunk_config = 'large'"
    )
    problems = readiness_problems(conn, MODEL_ID, "with_context")
    assert len(problems) == 1 and "preset large" in problems[0]
