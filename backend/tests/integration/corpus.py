"""Save small hand-written corpora for retrieval tests."""

from collections.abc import Sequence
from uuid import UUID

from app.embedding.base import Embedder
from app.ingestion.chunker import Chunk, Span
from app.ingestion.store import Conn, NewDocument, embed_pending, save_document


def chunks_of(texts: Sequence[str], section: str | None = None) -> list[Chunk]:
    return [
        Chunk(i, text, section, 1, 1, (Span(page=1, start=0, end=len(text)),), 0)
        for i, text in enumerate(texts)
    ]


def save_texts(
    conn: Conn,
    name: str,
    texts: Sequence[str],
    *,
    configs: Sequence[str] = ("small",),
    section: str | None = None,
) -> UUID:
    """One document whose chunks (per preset) are exactly `texts`. Context = name | section."""
    doc = NewDocument(title=name, content_hash=f"hash-{name}", page_count=1)
    doc_id, _ = save_document(conn, doc, {c: chunks_of(texts, section) for c in configs})
    return doc_id


def chunk_ids(conn: Conn, doc_id: UUID, config: str = "small") -> list[UUID]:
    rows = conn.execute(
        "SELECT id FROM chunks WHERE document_id = %s AND chunk_config = %s ORDER BY chunk_index",
        (doc_id, config),
    ).fetchall()
    return [r[0] for r in rows]


def embed_all(conn: Conn, embedder: Embedder) -> None:
    embed_pending(conn, embedder, "with_context")
