"""Vector search with pgvector (DECISIONS.md D-019, D-022).

Three ways to run the same query (D-024):
- "auto" (the default, used by retrieval): Postgres chooses the plan. No planner
  switch is set. On our ~1,000 chunks it chooses an exact scan; on a large table
  it would choose the partial HNSW index of the preset (migration 003).
- "hnsw" (MEASUREMENT ONLY, ann_vs_exact): force the HNSW index. Approximate:
  it may miss a true neighbour, which is what the script measures.
- "exact" (MEASUREMENT ONLY): force a scan of every chunk of the preset, no
  index. Always correct, the reference for HNSW.

The filter problem (D-019): HNSW applies extra WHERE filters (document ids,
embedding model) AFTER its graph walk, which normally visits only
`hnsw.ef_search` (default 40) candidates, so a filtered query could return
fewer than `limit` rows. Two HNSW parameters fix this, set per query for "auto"
and "hnsw" (they change nothing unless the plan uses HNSW):
- `hnsw.iterative_scan = strict_order` (pgvector >= 0.8): keep walking the
  graph until enough rows pass the filter, results still in distance order.
- `hnsw.ef_search = max(40, limit)`: the walk must be at least as wide as the
  number of rows we ask for.
"hnsw" also sets the planner switches `enable_seqscan = off` and
`enable_sort = off`. Every exact plan sorts by distance and HNSW is the only
path that does not, so the planner cannot silently swap the index for an exact
scan (it did with ~700 chunks, via a btree bitmap scan, while only seqscan was
off: D-024). "exact" sets `enable_indexscan = off`. Every setting is SET LOCAL
inside the search's own transaction, so none of them outlives one search.

Vectors are unit length (Embedder normalizes), so similarity = 1 - cosine
distance, between -1 and 1.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal
from uuid import UUID

from psycopg import sql

from app.embedding.base import Vector
from app.ingestion.store import Conn, to_pgvector
from app.retrieval.models import ChunkConfig, config_literal

VectorIndex = Literal["auto", "hnsw", "exact"]
PLANNER_SWITCHES = ("enable_seqscan", "enable_sort", "enable_indexscan")
EF_SEARCH_DEFAULT = 40  # pgvector's default; we only ever raise it


@dataclass(frozen=True, slots=True)
class VectorHit:
    chunk_id: UUID
    rank: int  # 1 = best
    similarity: float  # cosine similarity, 1 - (embedding <=> question)


_QUERY = """
SELECT id, 1 - (embedding <=> {q}::vector) AS similarity
FROM chunks
WHERE chunk_config = {cfg}
  AND embedding_model = {model}
  AND ({docs}::uuid[] IS NULL OR document_id = ANY({docs}::uuid[]))
ORDER BY embedding <=> {q}::vector
LIMIT {limit}
"""


def vector_query(config: ChunkConfig, *, positional: bool = False) -> sql.Composed:
    """The search SQL. The preset is a literal so the partial index always matches.

    positional=True gives $1..$4 placeholders (question, model, document ids,
    limit) for a server-side PREPARE; tests use it to check the generic plan.
    """
    if positional:
        q, model, docs, limit = (sql.SQL(f"${i}") for i in range(1, 5))
        return sql.SQL(_QUERY).format(
            q=q, cfg=config_literal(config), model=model, docs=docs, limit=limit
        )
    return sql.SQL(_QUERY).format(
        q=sql.Placeholder("q"),
        cfg=config_literal(config),
        model=sql.Placeholder("model"),
        docs=sql.Placeholder("docs"),
        limit=sql.Placeholder("limit"),
    )


def ef_search_for(limit: int, ef_search: int | None = None) -> int:
    """The HNSW walk width: at least `limit`, at least 40, or `ef_search` if larger."""
    return max(EF_SEARCH_DEFAULT, limit, ef_search or 0)


def session_settings(
    index: VectorIndex, limit: int, ef_search: int | None = None
) -> list[sql.Composed]:
    """SET LOCAL statements for one search (they end with its transaction).

    "auto" sets only the HNSW scan parameters; planner switches (PLANNER_SWITCHES)
    are set only for the forced measurement paths. `ef_search` can only widen
    the walk (ann_vs_exact's fallback, D-024).
    """
    if index == "exact":
        return [sql.SQL("SET LOCAL enable_indexscan = off").format()]
    if index not in ("auto", "hnsw"):
        raise ValueError(f"Unknown vector index {index!r}")
    hnsw_params = [
        sql.SQL("SET LOCAL hnsw.ef_search = {}").format(
            sql.Literal(ef_search_for(limit, ef_search))
        ),
        sql.SQL("SET LOCAL hnsw.iterative_scan = strict_order").format(),
    ]
    if index == "auto":
        return hnsw_params
    return [
        *hnsw_params,
        sql.SQL("SET LOCAL enable_seqscan = off").format(),
        # Every exact plan (seq scan, or a btree index/bitmap scan on chunk_config)
        # needs a Sort by distance; only HNSW returns rows already in that order.
        # On ~700 real chunks the planner chose a btree bitmap scan + sort while
        # only seqscan was off (D-024), so the sort itself is switched off.
        sql.SQL("SET LOCAL enable_sort = off").format(),
    ]


def _require_autocommit(conn: Conn) -> None:
    # SET LOCAL must end with our own transaction, not leak into the caller's.
    if not conn.autocommit:
        raise ValueError("retrieval needs a connection opened with autocommit=True")


def vector_search(
    conn: Conn,
    question_vector: Vector,
    *,
    config: ChunkConfig,
    model_id: str,
    limit: int,
    document_ids: Sequence[UUID] | None = None,
    index: VectorIndex = "auto",
    ef_search: int | None = None,
) -> list[VectorHit]:
    """Nearest chunks of one preset, embedded with `model_id`, best first.

    Rows with exactly equal similarity are ordered by chunk id, so the order is
    deterministic within the returned rows.
    """
    _require_autocommit(conn)
    if limit < 1:
        raise ValueError("limit must be at least 1")
    params = {
        "q": to_pgvector(question_vector),
        "model": model_id,
        "docs": list(document_ids) if document_ids is not None else None,
        "limit": limit,
    }
    with conn.transaction():
        for statement in session_settings(index, limit, ef_search):
            conn.execute(statement)
        rows = conn.execute(vector_query(config), params).fetchall()
    ordered = sorted(rows, key=lambda r: (-float(r[1]), r[0]))
    return [VectorHit(r[0], rank, float(r[1])) for rank, r in enumerate(ordered, 1)]


def similarities(
    conn: Conn, question_vector: Vector, chunk_ids: Sequence[UUID], model_id: str
) -> dict[UUID, float]:
    """Cosine similarity for given chunks (e.g. found only by keyword search).

    Chunks without an embedding from `model_id` are left out.
    """
    if not chunk_ids:
        return {}
    rows = conn.execute(
        "SELECT id, 1 - (embedding <=> %s::vector) FROM chunks"
        " WHERE id = ANY(%s::uuid[]) AND embedding_model = %s",
        (to_pgvector(question_vector), list(chunk_ids), model_id),
    ).fetchall()
    return {r[0]: float(r[1]) for r in rows}
