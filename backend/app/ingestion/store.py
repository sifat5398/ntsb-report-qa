"""Save documents and chunks, and embed chunks in resumable batches.

Guarantees (DECISIONS.md D-019, D-020):
- Idempotent: a file is identified by the sha256 of its bytes (content_hash),
  and a chunk by (document_id, chunk_config, chunk_index). Saving the same
  document twice creates no duplicates.
- One transaction saves the document AND the chunks of every preset, so a
  document never exists with only some of its chunks.
- Resumable: `embed_pending` commits after every batch. If it stops (request
  cap, daily quota, network), the next run continues with what is left.
- A chunk needs (re-)embedding when it has no embedding, or when the stored
  embed_hash / model differ from the current input (e.g. after switching the
  `embed_input` setting). Unchanged chunks are never sent again.
- documents.status = 'ready' means: no chunk of this document has
  embedding IS NULL.

Connections must be opened with autocommit=True: each `conn.transaction()`
block below is then a real transaction that commits when the block ends.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Literal, Protocol
from uuid import UUID

import psycopg
from psycopg.rows import TupleRow

from app.embedding.base import Embedder, Vector
from app.ingestion.chunker import Chunk

Conn = psycopg.Connection[TupleRow]
EmbedInputMode = Literal["with_context", "text_only"]
DEFAULT_BATCH_SIZE = 100


@dataclass(frozen=True, slots=True)
class NewDocument:
    title: str
    content_hash: str
    page_count: int
    accident_number: str | None = None
    source_url: str | None = None


class DocumentMeta(Protocol):
    """Metadata for one report, e.g. a row of data/corpus/manifest.csv (D-026)."""

    @property
    def accident_number(self) -> str: ...
    @property
    def title(self) -> str: ...
    @property
    def source_url(self) -> str: ...


@dataclass(frozen=True, slots=True)
class EmbedReport:
    embedded: int
    batches: int


def _require_autocommit(conn: Conn) -> None:
    if not conn.autocommit:
        raise ValueError("store functions need a connection opened with autocommit=True")


def build_context(doc: NewDocument, section: str | None) -> str:
    """'ANC21LA073 | Probable Cause and Findings' (falls back to the title)."""
    name = doc.accident_number or doc.title
    return f"{name} | {section}" if section else name


def embed_input(context: str, text: str, mode: EmbedInputMode) -> str:
    """The exact text sent to the embedder. The stored chunk text never changes."""
    return f"{context}\n\n{text}" if mode == "with_context" else text


def sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def spans_json(chunk: Chunk) -> str:
    return json.dumps([{"page": s.page, "start": s.start, "end": s.end} for s in chunk.spans])


def to_pgvector(vector: Vector) -> str:
    return "[" + ",".join(repr(float(x)) for x in vector) + "]"


def save_document(
    conn: Conn, doc: NewDocument, chunks_by_config: Mapping[str, Sequence[Chunk]]
) -> tuple[UUID, bool]:
    """Insert the document and all its chunks in ONE transaction.

    Returns (document id, created). Re-running with the same file changes nothing.
    """
    if not chunks_by_config or any(not chunks for chunks in chunks_by_config.values()):
        raise ValueError("Every chunk preset needs at least one chunk")
    _require_autocommit(conn)
    with conn.transaction():
        row = conn.execute(
            "INSERT INTO documents (title, source_url, accident_number, content_hash, page_count)"
            " VALUES (%s, %s, %s, %s, %s) ON CONFLICT (content_hash) DO NOTHING RETURNING id",
            (doc.title, doc.source_url, doc.accident_number, doc.content_hash, doc.page_count),
        ).fetchone()
        created = row is not None
        if row is None:
            row = conn.execute(
                "SELECT id FROM documents WHERE content_hash = %s", (doc.content_hash,)
            ).fetchone()
        assert row is not None
        document_id: UUID = row[0]
        with conn.cursor() as cur:
            cur.executemany(
                "INSERT INTO chunks (document_id, chunk_config, chunk_index, section, context,"
                " text, page_start, page_end, spans, overlap_chars)"
                " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s::jsonb, %s)"
                " ON CONFLICT (document_id, chunk_config, chunk_index) DO NOTHING",
                [
                    (
                        document_id,
                        config,
                        c.index,
                        c.section,
                        build_context(doc, c.section),
                        c.text,
                        c.page_start,
                        c.page_end,
                        spans_json(c),
                        c.overlap_chars,
                    )
                    for config, chunks in chunks_by_config.items()
                    for c in chunks
                ],
            )
        refresh_status(conn, document_id)
    return document_id, created


def update_metadata(conn: Conn, content_hash: str, meta: DocumentMeta) -> bool:
    """Set title and source_url of an ingested document. Chunks and embeddings stay as they are.

    Only a document with the same accident number is touched (the embedded context
    depends on it). Returns True when something changed.
    """
    row = conn.execute(
        "UPDATE documents SET title = %(title)s, source_url = %(url)s, updated_at = now()"
        " WHERE content_hash = %(hash)s AND accident_number = %(number)s"
        " AND (title IS DISTINCT FROM %(title)s OR source_url IS DISTINCT FROM %(url)s)"
        " RETURNING id",
        {
            "title": meta.title,
            "url": meta.source_url or None,
            "hash": content_hash,
            "number": meta.accident_number,
        },
    ).fetchone()
    return row is not None


def refresh_status(conn: Conn, document_id: UUID) -> str:
    row = conn.execute(
        "UPDATE documents SET updated_at = now(), status = CASE WHEN EXISTS ("
        "   SELECT 1 FROM chunks WHERE document_id = %(id)s AND embedding IS NULL"
        " ) THEN 'processing' ELSE 'ready' END"
        " WHERE id = %(id)s AND status <> 'failed' RETURNING status",
        {"id": document_id},
    ).fetchone()
    return str(row[0]) if row else "failed"


@dataclass(frozen=True, slots=True)
class _Pending:
    id: UUID
    document_id: UUID
    input: str


def pending_chunks(
    conn: Conn, model_id: str, mode: EmbedInputMode, document_id: UUID | None = None
) -> list[_Pending]:
    rows = conn.execute(
        "SELECT id, document_id, context, text, embed_hash, embedding_model FROM chunks"
        " WHERE (%(doc)s::uuid IS NULL OR document_id = %(doc)s::uuid)"
        " ORDER BY document_id, chunk_config, chunk_index",
        {"doc": document_id},
    ).fetchall()
    pending: list[_Pending] = []
    for chunk_id, doc_id, context, text, stored_hash, stored_model in rows:
        text_in = embed_input(context, text, mode)
        if stored_model != model_id or stored_hash != sha256(text_in):
            pending.append(_Pending(chunk_id, doc_id, text_in))
    return pending


def embed_pending(
    conn: Conn,
    embedder: Embedder,
    mode: EmbedInputMode,
    *,
    batch_size: int = DEFAULT_BATCH_SIZE,
    document_id: UUID | None = None,
    on_batch: Callable[[int, int], None] | None = None,
) -> EmbedReport:
    """Embed every chunk that needs it, committing after each batch.

    Errors (request cap, daily quota, network) propagate AFTER the finished
    batches are committed, so a later run resumes where this one stopped.
    `on_batch(done, total)` is called after each committed batch.
    """
    _require_autocommit(conn)
    todo = pending_chunks(conn, embedder.model_id, mode, document_id)
    embedded = batches = 0
    for start in range(0, len(todo), batch_size):
        batch = todo[start : start + batch_size]
        vectors = embedder.embed_documents([p.input for p in batch])
        with conn.transaction():
            with conn.cursor() as cur:
                cur.executemany(
                    "UPDATE chunks SET embedding = %s::vector, embedding_model = %s,"
                    " embed_hash = %s, embedded_at = now() WHERE id = %s",
                    [
                        (to_pgvector(v), embedder.model_id, sha256(p.input), p.id)
                        for p, v in zip(batch, vectors, strict=True)
                    ],
                )
            for doc_id in dict.fromkeys(p.document_id for p in batch):
                refresh_status(conn, doc_id)
        embedded += len(batch)
        batches += 1
        if on_batch is not None:
            on_batch(embedded, len(todo))
    return EmbedReport(embedded=embedded, batches=batches)


def coverage(conn: Conn, model_id: str, mode: EmbedInputMode) -> dict[str, tuple[int, int]]:
    """Per preset: (chunks embedded with exactly this model AND input mode, all chunks).

    Used to report ingestion state and, in Phase 6, to check that every chunk of
    the evaluated preset was embedded in the mode the run claims (D-022).
    """
    result: dict[str, tuple[int, int]] = {}
    rows = conn.execute(
        "SELECT chunk_config, context, text, embed_hash, embedding_model FROM chunks"
    ).fetchall()
    for config, context, text, stored_hash, stored_model in rows:
        done, total = result.get(config, (0, 0))
        current = stored_model == model_id and stored_hash == sha256(
            embed_input(context, text, mode)
        )
        result[config] = (done + current, total + 1)
    return dict(sorted(result.items()))


def mark_failed(conn: Conn, document_id: UUID, error: str) -> None:
    with conn.transaction():
        conn.execute(
            "UPDATE documents SET status = 'failed', error = %s, updated_at = now() WHERE id = %s",
            (error[:1000], document_id),
        )
