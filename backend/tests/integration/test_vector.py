"""Vector search against a REAL Postgres with pgvector (FakeEmbedder: no network)."""

from collections.abc import Iterator

import psycopg
import pytest
from corpus import chunk_ids, embed_all, save_texts
from psycopg import sql

from app.embedding.base import Embedder
from app.embedding.fake import FakeEmbedder
from app.ingestion.store import Conn, embed_input, to_pgvector
from app.retrieval.ann_check import explain, plan_matches
from app.retrieval.models import CHUNK_CONFIGS, ChunkConfig
from app.retrieval.vector import (
    VectorIndex,
    session_settings,
    similarities,
    vector_query,
    vector_search,
)

pytestmark = pytest.mark.integration

EMBEDDER = Embedder(FakeEmbedder())
MODEL = EMBEDDER.model_id


@pytest.fixture
def conn(migrated_db: str) -> Iterator[Conn]:
    with psycopg.connect(migrated_db, autocommit=True) as c:
        yield c


def texts(prefix: str, n: int) -> list[str]:
    return [f"{prefix} chunk number {i} about the accident." for i in range(n)]


def query_for(name: str, text: str) -> list[float]:
    # FakeEmbedder vectors depend only on the text, so the chunk's own embed
    # input as the question gives distance 0 to that chunk.
    return EMBEDDER.embed_query(embed_input(name, text, "with_context"))


@pytest.mark.parametrize("index", ["auto", "hnsw", "exact"])
def test_own_input_comes_back_first_with_similarity_one(conn: Conn, index: VectorIndex) -> None:
    corpus = texts("alpha", 20)
    doc = save_texts(conn, "REPORT1", corpus)
    embed_all(conn, EMBEDDER)
    hits = vector_search(
        conn, query_for("REPORT1", corpus[7]), config="small", model_id=MODEL, limit=5, index=index
    )
    assert hits[0].chunk_id == chunk_ids(conn, doc)[7]
    assert hits[0].similarity == pytest.approx(1.0, abs=1e-5)
    assert [h.rank for h in hits] == [1, 2, 3, 4, 5]
    assert all(a.similarity >= b.similarity for a, b in zip(hits, hits[1:], strict=False))


def test_never_returns_the_other_preset(conn: Conn) -> None:
    corpus = texts("alpha", 10)
    doc = save_texts(conn, "REPORT1", corpus, configs=("small", "large"))
    embed_all(conn, EMBEDDER)
    q = query_for("REPORT1", corpus[0])
    for config in CHUNK_CONFIGS:
        hits = vector_search(conn, q, config=config, model_id=MODEL, limit=50)
        assert {h.chunk_id for h in hits} == set(chunk_ids(conn, doc, config))


def test_only_chunks_of_the_current_model_are_searched(conn: Conn) -> None:
    corpus = texts("alpha", 5)
    save_texts(conn, "REPORT1", corpus)
    embed_all(conn, EMBEDDER)
    q = query_for("REPORT1", corpus[0])
    assert vector_search(conn, q, config="small", model_id="other-model@768", limit=5) == []


def test_filter_applied_after_the_hnsw_walk_still_returns_k_rows(conn: Conn) -> None:
    """The D-019 post-filter problem, reproduced, then fixed.

    200 chunks carry another model id; only 5 carry ours. No btree index can
    serve the model filter, so Postgres walks the HNSW graph (~40 nearest
    candidates, mostly the other model's) and filters AFTER the walk. Without
    iterative scan that keeps fewer than 5 rows; with our settings, all 5, in
    the same order as the exact scan.
    """
    many = texts("alpha", 200)
    save_texts(conn, "A", many)
    few = save_texts(conn, "B", texts("beta", 5))
    embed_all(conn, EMBEDDER)
    conn.execute(
        "UPDATE chunks SET embedding_model = 'other-model@768' WHERE document_id <> %s", (few,)
    )
    q = query_for("A", many[0])
    params = {"q": to_pgvector(q), "model": MODEL, "docs": None, "limit": 5}

    with conn.transaction():  # the problem: iterative scan OFF
        conn.execute("SET LOCAL enable_seqscan = off")
        conn.execute("SET LOCAL hnsw.iterative_scan = off")
        plan = conn.execute(sql.SQL("EXPLAIN ") + vector_query("small"), params).fetchall()
        without = conn.execute(vector_query("small"), params).fetchall()

    hnsw = vector_search(conn, q, config="small", model_id=MODEL, limit=5, index="hnsw")
    exact = vector_search(conn, q, config="small", model_id=MODEL, limit=5, index="exact")
    print(f"\nrows with our model: without iterative scan {len(without)}, with {len(hnsw)}")
    assert any("chunks_embedding_hnsw_small" in str(r[0]) for r in plan)
    assert len(without) < 5
    assert [h.chunk_id for h in hnsw] == [h.chunk_id for h in exact]
    assert {h.chunk_id for h in hnsw} == set(chunk_ids(conn, few))


def test_document_filter_returns_the_same_rows_as_exact(conn: Conn) -> None:
    # With a selective document filter the planner may prefer the btree index on
    # document_id plus a sort (an exact search); either plan must give these rows.
    many = texts("alpha", 200)
    save_texts(conn, "A", many)
    few = save_texts(conn, "B", texts("beta", 5))
    embed_all(conn, EMBEDDER)
    q = query_for("A", many[0])
    hnsw = vector_search(
        conn, q, config="small", model_id=MODEL, limit=5, document_ids=[few], index="hnsw"
    )
    exact = vector_search(
        conn, q, config="small", model_id=MODEL, limit=5, document_ids=[few], index="exact"
    )
    assert [h.chunk_id for h in hnsw] == [h.chunk_id for h in exact]
    assert {h.chunk_id for h in hnsw} == set(chunk_ids(conn, few))
    assert vector_search(conn, q, config="small", model_id=MODEL, limit=5, document_ids=[]) == []


def test_limit_above_ef_search_still_returns_limit_rows(conn: Conn) -> None:
    corpus = texts("alpha", 120)
    save_texts(conn, "REPORT1", corpus)
    embed_all(conn, EMBEDDER)
    hits = vector_search(
        conn,
        query_for("REPORT1", corpus[0]),
        config="small",
        model_id=MODEL,
        limit=100,
        index="hnsw",
    )
    assert len(hits) == 100


def _plan(conn: Conn, statement: sql.Composable, settings: list[sql.Composed]) -> str:
    """EXPLAIN of the GENERIC plan of a prepared statement (what psycopg reuses
    after 5 runs). Must run with our own session settings; the hnsw settings
    already include enable_seqscan = off, so a tiny test table cannot make
    the planner prefer a full scan (D-022)."""
    with conn.transaction():
        for s in settings:
            conn.execute(s)
        conn.execute("SET LOCAL plan_cache_mode = force_generic_plan")
        conn.execute(sql.SQL("PREPARE vq(vector, text, uuid[], int) AS {}").format(statement))
        q = to_pgvector(EMBEDDER.embed_query("probable cause"))
        rows = conn.execute(
            sql.SQL("EXPLAIN EXECUTE vq({}, {}, NULL, 10)").format(
                sql.Literal(q), sql.Literal(MODEL)
            )
        ).fetchall()
        conn.execute("DEALLOCATE vq")
    return "\n".join(str(r[0]) for r in rows)


@pytest.mark.parametrize("config", ["small", "large"])
def test_generic_prepared_plan_uses_the_presets_partial_index(
    conn: Conn, config: ChunkConfig
) -> None:
    save_texts(conn, "REPORT1", texts("alpha", 30), configs=("small", "large"))
    embed_all(conn, EMBEDDER)
    plan = _plan(conn, vector_query(config, positional=True), session_settings("hnsw", 10))
    print(f"\n{plan}")
    assert f"chunks_embedding_hnsw_{config}" in plan


def test_exact_search_does_not_use_the_index(conn: Conn) -> None:
    save_texts(conn, "REPORT1", texts("alpha", 30))
    embed_all(conn, EMBEDDER)
    plan = _plan(conn, vector_query("small", positional=True), session_settings("exact", 10))
    print(f"\n{plan}")
    assert "hnsw" not in plan
    assert "Sort" in plan  # every candidate's distance is computed and sorted


def test_similarities_for_given_chunks(conn: Conn) -> None:
    corpus = texts("alpha", 5)
    doc = save_texts(conn, "REPORT1", corpus)
    embed_all(conn, EMBEDDER)
    ids = chunk_ids(conn, doc)
    sims = similarities(conn, query_for("REPORT1", corpus[2]), ids[1:3], MODEL)
    assert set(sims) == set(ids[1:3])
    assert sims[ids[2]] == pytest.approx(1.0, abs=1e-5)
    assert similarities(conn, query_for("REPORT1", corpus[2]), [], MODEL) == {}


def test_non_autocommit_connection_is_refused(migrated_db: str) -> None:
    with psycopg.connect(migrated_db) as c, pytest.raises(ValueError, match="autocommit"):
        vector_search(c, [0.0] * 768, config="small", model_id=MODEL, limit=5)


@pytest.mark.parametrize("config", ["small", "large"])
def test_ann_check_explain_proves_which_path_runs(conn: Conn, config: ChunkConfig) -> None:
    # The same SQL and session settings vector_search uses, with real values (D-024).
    corpus = texts("alpha", 30)
    save_texts(conn, "REPORT1", corpus, configs=("small", "large"))
    embed_all(conn, EMBEDDER)
    q = query_for("REPORT1", corpus[0])
    plans = {
        index: explain(conn, q, config=config, model_id=MODEL, limit=10, index=index)
        for index in ("exact", "hnsw")
    }
    print(f"\n{plans['exact']}\n{plans['hnsw']}")
    assert plan_matches(plans["exact"], config, "exact")
    assert plan_matches(plans["hnsw"], config, "hnsw")
    assert not plan_matches(plans["hnsw"], config, "exact")


def test_wider_ef_search_returns_the_exact_rows(conn: Conn) -> None:
    corpus = texts("alpha", 60)
    save_texts(conn, "REPORT1", corpus)
    embed_all(conn, EMBEDDER)
    q = query_for("REPORT1", corpus[3])
    exact = vector_search(conn, q, config="small", model_id=MODEL, limit=10, index="exact")
    wide = vector_search(
        conn, q, config="small", model_id=MODEL, limit=10, index="hnsw", ef_search=100
    )
    assert [h.chunk_id for h in wide] == [h.chunk_id for h in exact]


def test_hnsw_path_uses_the_index_on_a_corpus_sized_table(conn: Conn) -> None:
    """Regression (D-024). With ~700 real chunks the planner chose a bitmap scan
    on the unique (document_id, chunk_config, chunk_index) btree plus a sort,
    which is an EXACT search, although enable_seqscan was off. The "hnsw" path
    must turn bitmap scans off too, or it silently measures exact search."""
    for n in range(7):
        save_texts(conn, f"REPORT{n}", texts(f"report {n}", 100))
    embed_all(conn, EMBEDDER)
    conn.execute("ANALYZE chunks")
    q = query_for("REPORT0", texts("report 0", 100)[0])
    for limit in (10, 51):
        plan = explain(conn, q, config="small", model_id=MODEL, limit=limit, index="hnsw")
        print(f"\n{plan}")
        assert plan_matches(plan, "small", "hnsw")


WATCHED = (
    "enable_seqscan",
    "enable_sort",
    "enable_indexscan",
    "hnsw.ef_search",
    "hnsw.iterative_scan",
)


def settings_now(conn: Conn) -> dict[str, str]:
    rows = conn.execute(
        "SELECT name, setting FROM pg_settings WHERE name = ANY(%s)", (list(WATCHED),)
    ).fetchall()
    assert len(rows) == len(WATCHED)
    return {str(r[0]): str(r[1]) for r in rows}


@pytest.mark.parametrize("index", ["auto", "hnsw", "exact"])
def test_no_setting_outlives_one_search(conn: Conn, index: VectorIndex) -> None:
    """Planner switches belong to the forced measurement paths only (D-024).
    SET LOCAL inside the search's own transaction must leave the session as it was,
    for the next query on the same connection, even after a failed search."""
    corpus = texts("alpha", 20)
    save_texts(conn, "REPORT1", corpus)
    embed_all(conn, EMBEDDER)
    before = settings_now(conn)
    assert before["enable_sort"] == "on" and before["enable_seqscan"] == "on"
    q = query_for("REPORT1", corpus[0])
    vector_search(conn, q, config="small", model_id=MODEL, limit=5, index=index, ef_search=100)
    assert settings_now(conn) == before
    with pytest.raises(psycopg.errors.DataException):  # wrong dimension: fails mid-search
        vector_search(conn, [1.0, 0.0], config="small", model_id=MODEL, limit=5, index=index)
    assert settings_now(conn) == before
