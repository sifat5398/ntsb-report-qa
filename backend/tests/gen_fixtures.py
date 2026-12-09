"""RetrievedChunk objects for generation unit tests (no database)."""

from uuid import UUID, uuid5

from app.retrieval.service import RetrievedChunk

NS = UUID("00000000-0000-0000-0000-000000000000")


def make_chunk(
    rank: int,
    text: str,
    *,
    accident_number: str = "ANC21LA073",
    section: str | None = "Analysis",
    pages: tuple[int, int] = (3, 3),
    similarity: float | None = 0.7,
    spans: list[dict[str, int]] | None = None,
) -> RetrievedChunk:
    return RetrievedChunk(
        rank=rank,
        score=1.0 / rank,
        chunk_id=uuid5(NS, f"chunk-{accident_number}-{rank}"),
        document_id=uuid5(NS, f"doc-{accident_number}"),
        title=f"CESSNA 208, {accident_number}",
        accident_number=accident_number,
        chunk_config="small",
        chunk_index=rank,
        section=section,
        text=text,
        page_start=pages[0],
        page_end=pages[1],
        spans=spans or [{"page": pages[0], "start": 0, "end": len(text)}],
        similarity=similarity,
        vector_rank=rank,
        keyword_rank=None,
        keyword_score=None,
    )
