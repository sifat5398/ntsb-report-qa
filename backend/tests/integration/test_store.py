"""Store + resumable embedding against a REAL Postgres (FakeEmbedder: no network)."""

from collections.abc import Iterator
from pathlib import Path

import psycopg
import pytest

from app.embedding.base import Embedder, EmbeddingError
from app.embedding.cache import CachedEmbedder, EmbeddingCache
from app.embedding.fake import FakeEmbedder
from app.ingestion.chunker import LARGE, SMALL, Chunk, chunk_pages
from app.ingestion.cleaner import clean_pages
from app.ingestion.models import Page
from app.ingestion.store import (
    Conn,
    EmbedInputMode,
    NewDocument,
    build_context,
    embed_input,
    embed_pending,
    save_document,
    to_pgvector,
)

pytestmark = pytest.mark.integration

FIXTURE = Path(__file__).parents[1] / "fixtures" / "text" / "ANC21LA073_pages_1-2.txt"
DOC = NewDocument(
    title="ANC21LA073 final report",
    content_hash="sha256-of-the-file-bytes",
    page_count=2,
    accident_number="ANC21LA073",
)


def fixture_pages() -> tuple[Page, ...]:
    raw = FIXTURE.read_text(encoding="utf-8").split("\f")
    return clean_pages([Page(i + 1, t) for i, t in enumerate(raw)]).pages


def both_presets() -> dict[str, list[Chunk]]:
    pages = fixture_pages()
    return {"small": chunk_pages(pages, SMALL), "large": chunk_pages(pages, LARGE)}


@pytest.fixture
def conn(migrated_db: str) -> Iterator[Conn]:
    with psycopg.connect(migrated_db, autocommit=True) as c:
        yield c


def count(conn: Conn, query: str, *params: object) -> int:
    row = conn.execute(query.encode(), params or None).fetchone()
    assert row is not None
    return int(row[0])


def status(conn: Conn) -> str:
    row = conn.execute("SELECT status FROM documents").fetchone()
    assert row is not None
    return str(row[0])


# --- idempotent saving --------------------------------------------------------


def test_saving_the_same_document_twice_creates_no_duplicates(conn: Conn) -> None:
    chunks = both_presets()
    expected = len(chunks["small"]) + len(chunks["large"])
    first_id, first_created = save_document(conn, DOC, chunks)
    second_id, second_created = save_document(conn, DOC, both_presets())
    print(f"\nchunks per preset: small={len(chunks['small'])} large={len(chunks['large'])}")
    assert (first_created, second_created) == (True, False)
    assert first_id == second_id
    assert count(conn, "SELECT count(*) FROM documents") == 1
    assert count(conn, "SELECT count(*) FROM chunks") == expected


def test_stored_text_is_exact_and_context_is_separate(conn: Conn) -> None:
    chunks = both_presets()
    save_document(conn, DOC, chunks)
    rows = conn.execute(
        "SELECT chunk_index, text, context, spans FROM chunks"
        " WHERE chunk_config = 'small' ORDER BY chunk_index"
    ).fetchall()
    for (index, text, context, spans), chunk in zip(rows, chunks["small"], strict=True):
        assert (index, text) == (chunk.index, chunk.text)
        assert context == build_context(DOC, chunk.section)
        assert spans == [{"page": s.page, "start": s.start, "end": s.end} for s in chunk.spans]


def test_document_and_all_presets_are_saved_in_one_transaction(conn: Conn) -> None:
    chunks = both_presets()
    good = chunks["large"][0]
    broken = Chunk(1, "   ", good.section, 1, 1, good.spans, 0)  # violates CHECK (empty text)
    with pytest.raises(psycopg.errors.CheckViolation):
        save_document(conn, DOC, {"small": chunks["small"], "large": [good, broken]})
    assert count(conn, "SELECT count(*) FROM documents") == 0
    assert count(conn, "SELECT count(*) FROM chunks") == 0


def test_a_preset_without_chunks_is_refused(conn: Conn) -> None:
    with pytest.raises(ValueError, match="at least one chunk"):
        save_document(conn, DOC, {"small": both_presets()["small"], "large": []})


def test_non_autocommit_connection_is_refused(migrated_db: str) -> None:
    with psycopg.connect(migrated_db) as c, pytest.raises(ValueError, match="autocommit"):
        save_document(c, DOC, both_presets())


# --- search -------------------------------------------------------------------


def test_full_text_search_matches_the_context_not_only_the_text(conn: Conn) -> None:
    doc = NewDocument("Example", "hash-2", 1, accident_number="XYZ99FA001")
    pages = [Page(1, "Analysis\nThe airplane struck trees after takeoff.")]
    save_document(conn, doc, {"small": chunk_pages(pages, SMALL)})
    text, context = conn.execute("SELECT text, context FROM chunks").fetchone() or ("", "")
    assert "XYZ99FA001" not in text and "Analysis" not in text
    assert context == "XYZ99FA001 | Analysis"
    for query in ["XYZ99FA001", "analysis", "struck trees"]:
        hits = count(
            conn, "SELECT count(*) FROM chunks WHERE tsv @@ plainto_tsquery('english', %s)", query
        )
        assert hits == 1, query


def test_nearest_vector_is_the_matching_chunk_within_one_preset(conn: Conn) -> None:
    chunks = both_presets()
    save_document(conn, DOC, chunks)
    embedder = Embedder(FakeEmbedder())
    embed_pending(conn, embedder, "with_context")
    target = chunks["small"][3]
    question = embed_input(build_context(DOC, target.section), target.text, "with_context")
    row = conn.execute(
        "SELECT chunk_index, embedding <=> %s::vector AS distance FROM chunks"
        " WHERE chunk_config = 'small' ORDER BY distance LIMIT 1",
        (to_pgvector(embedder.embed_query(question)),),
    ).fetchone()
    assert row is not None
    assert row[0] == 3
    assert row[1] == pytest.approx(0.0, abs=1e-5)


# --- resumable embedding --------------------------------------------------------


def test_resume_after_failure_embeds_each_chunk_exactly_once(conn: Conn) -> None:
    save_document(conn, DOC, both_presets())
    total = count(conn, "SELECT count(*) FROM chunks")

    failing = FakeEmbedder(fail_after_requests=2)
    with pytest.raises(EmbeddingError):
        embed_pending(conn, Embedder(failing), "with_context", batch_size=5)
    done_after_failure = count(conn, "SELECT count(*) FROM chunks WHERE embedding IS NOT NULL")
    status_after_failure = status(conn)

    second = FakeEmbedder()
    report = embed_pending(conn, Embedder(second), "with_context", batch_size=5)

    third = FakeEmbedder()
    nothing_left = embed_pending(conn, Embedder(third), "with_context", batch_size=5)

    print(
        f"\ntotal chunks: {total}"
        f"\nrun 1 (fails after 2 requests): embedded {done_after_failure},"
        f" status={status_after_failure}"
        f"\nrun 2: embedded {report.embedded} in {report.batches} requests,"
        f" status={status(conn)}"
        f"\nrun 3: embedded {nothing_left.embedded}, requests={third.requests}"
    )
    assert done_after_failure == 10  # 2 committed batches of 5
    assert status_after_failure == "processing"
    assert report.embedded == total - 10
    assert second.texts_embedded == total - 10  # finished chunks were not sent again
    assert count(conn, "SELECT count(*) FROM chunks WHERE embedding IS NULL") == 0
    assert status(conn) == "ready"
    assert (nothing_left.embedded, third.requests) == (0, 0)


def test_switching_embed_input_re_embeds_and_cache_makes_switching_back_free(
    conn: Conn, tmp_path: Path
) -> None:
    save_document(conn, DOC, both_presets())
    total = count(conn, "SELECT count(*) FROM chunks")
    fake = FakeEmbedder()
    embedder = Embedder(CachedEmbedder(fake, EmbeddingCache(tmp_path / "c.sqlite")))

    modes: list[EmbedInputMode] = ["with_context", "with_context", "text_only", "with_context"]
    runs = [embed_pending(conn, embedder, mode).embedded for mode in modes]
    print(f"\nembedded per run: {runs}; real fake requests: {fake.requests}")
    assert runs == [total, 0, total, total]
    # Each UNIQUE input is sent once (identical small/large chunks share one), and
    # the switch back to with_context is served entirely from the cache.
    rows = conn.execute("SELECT context, text FROM chunks").fetchall()
    unique = {embed_input(c, t, m) for c, t in rows for m in ("with_context", "text_only")}
    print(f"unique inputs: {len(unique)}; texts actually sent: {fake.texts_embedded}")
    assert fake.texts_embedded == len(unique)
    stored = conn.execute("SELECT DISTINCT embedding_model FROM chunks").fetchall()
    assert stored == [("fake-embedding@768",)]


def test_failed_status_is_not_overwritten(conn: Conn) -> None:
    from app.ingestion.store import mark_failed

    doc_id, _ = save_document(conn, DOC, both_presets())
    mark_failed(conn, doc_id, "parse error")
    embed_pending(conn, Embedder(FakeEmbedder()), "with_context")
    assert status(conn) == "failed"
