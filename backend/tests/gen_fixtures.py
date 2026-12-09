"""Helpers for generation tests: RetrievedChunk objects, model replies, source labels."""

import json
import re
from uuid import UUID, uuid5

from app.retrieval.service import RetrievalResult, RetrievedChunk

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


def make_retrieval(chunks: list[RetrievedChunk], question: str = "Why?") -> RetrievalResult:
    return RetrievalResult(
        question=question,
        strategy="hybrid",
        config="small",
        k=10,
        index="auto",
        embedding_model="fake-embedding@768",
        chunks=chunks,
        vector_candidates=tuple(c.chunk_id for c in chunks),
        keyword_candidates=(),
        keyword_stems=(),
        keyword_and_matches=0,
        collapse=True,
    )


def reply(*claims: tuple[str, list[tuple[str, str]]], answerable: bool = True) -> str:
    """The model's JSON: claims as (text, [(source, quote), ...])."""
    return json.dumps(
        {
            "answerable": answerable,
            "claims": [
                {"text": t, "citations": [{"source": s, "quote": q} for s, q in cites]}
                for t, cites in claims
            ],
        }
    )


def label_of(prompt: str, phrase: str) -> str:
    """The source label whose block contains `phrase` (what a good model would cite)."""
    for match in re.finditer(r"<<<SOURCE (S\d+) (\w+)>>>(.*?)<<<END \1 \2>>>", prompt, re.S):
        if phrase in match.group(3):
            return match.group(1)
    raise AssertionError(f"{phrase!r} is in no source")
