"""retrieve(): the ONE entry point for every strategy (DESIGN.md §8, DECISIONS.md D-022).

The API, the evaluation and the scripts all call this function, so Phase 6
measures the real code path.

Every strategy runs BOTH searches (vector top-N and keyword top-N, N = 50) and
only differs in how the final top-k is ordered:
- "vector":  by cosine similarity (strategy A)
- "keyword": by keyword score (strategy K, a diagnostic, not offered to users)
- "hybrid":  by Reciprocal Rank Fusion of the two lists (strategy B)
So every returned chunk carries its vector rank + cosine similarity AND its
keyword rank + score, whichever strategy chose it. Phase 5's "I don't know"
check uses the cosine similarity, which exists for every embedded chunk, even
one found only by keyword search; RRF scores are not calibrated.
Rerank (strategy C) is a later step.

`collapse=True` drops same-document near-duplicates from the top-k (D-027,
D-029; app.retrieval.dedup). It is a switch so Phase 6 can measure retrieval
with and without it; the default keeps Phase 4's behaviour.
"""

from __future__ import annotations

import time
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any, Literal, get_args
from uuid import UUID

from app.embedding.base import Embedder
from app.ingestion.store import Conn
from app.retrieval.dedup import collapse as collapse_duplicates
from app.retrieval.fusion import rrf
from app.retrieval.keyword import keyword_search
from app.retrieval.models import ChunkConfig
from app.retrieval.vector import VectorIndex, similarities, vector_search

Strategy = Literal["vector", "keyword", "hybrid"]
STRATEGIES: tuple[Strategy, ...] = get_args(Strategy)
CANDIDATES = 50  # per search, before fusion (D-022)


@dataclass(frozen=True, slots=True)
class RetrievedChunk:
    rank: int  # final rank, 1 = best
    score: float  # the strategy's score: cosine, keyword score or RRF score
    chunk_id: UUID
    document_id: UUID
    title: str
    accident_number: str | None
    chunk_config: str
    chunk_index: int
    section: str | None
    text: str  # the exact stored slice; cite this
    page_start: int
    page_end: int
    spans: list[dict[str, int]]
    similarity: float | None  # cosine; None only if not embedded with this model
    vector_rank: int | None  # rank in the vector top-N, None if not in it
    keyword_rank: int | None  # rank in the keyword top-N, None if not in it
    keyword_score: float | None


@dataclass(frozen=True, slots=True)
class RetrievalResult:
    question: str
    strategy: Strategy
    config: ChunkConfig
    k: int
    index: VectorIndex
    embedding_model: str
    chunks: list[RetrievedChunk]
    vector_candidates: tuple[UUID, ...]  # vector top-N, best first
    keyword_candidates: tuple[UUID, ...]  # keyword top-N, best first
    keyword_stems: tuple[str, ...]
    keyword_and_matches: int  # chunks containing ALL stems (logged for comparison)
    timings_ms: dict[str, float] = field(default_factory=dict)
    collapse: bool = False
    collapsed: tuple[UUID, ...] = ()  # near-duplicates skipped on the way to k, best first


_FETCH = """
SELECT c.id, c.document_id, d.title, d.accident_number, c.chunk_config, c.chunk_index,
       c.section, c.text, c.page_start, c.page_end, c.spans
FROM chunks c JOIN documents d ON d.id = c.document_id
WHERE c.id = ANY(%s::uuid[])
"""


class _Clock:
    def __init__(self) -> None:
        self.timings: dict[str, float] = {}
        self._start = self._last = time.perf_counter()

    def lap(self, stage: str) -> None:
        now = time.perf_counter()
        self.timings[stage] = round((now - self._last) * 1000, 2)
        self._last = now

    def total(self) -> dict[str, float]:
        self.timings["total"] = round((time.perf_counter() - self._start) * 1000, 2)
        return self.timings


def retrieve(
    conn: Conn,
    embedder: Embedder,
    question: str,
    strategy: Strategy,
    *,
    config: ChunkConfig = "small",
    k: int = 10,
    document_ids: Sequence[UUID] | None = None,
    candidates: int = CANDIDATES,
    index: VectorIndex = "auto",
    collapse: bool = False,
) -> RetrievalResult:
    if strategy not in STRATEGIES:
        raise ValueError(f"Unknown strategy {strategy!r}; use one of {STRATEGIES}")
    if not question.strip():
        raise ValueError("The question is empty")
    if k < 1 or candidates < k:
        raise ValueError("Need 1 <= k <= candidates")

    clock = _Clock()
    question_vector = embedder.embed_query(question)  # RETRIEVAL_QUERY, plain question
    clock.lap("embed")
    vector_hits = vector_search(
        conn,
        question_vector,
        config=config,
        model_id=embedder.model_id,
        limit=candidates,
        document_ids=document_ids,
        index=index,
    )
    clock.lap("vector")
    keyword = keyword_search(
        conn, question, config=config, limit=candidates, document_ids=document_ids
    )
    clock.lap("keyword")

    by_vector = {h.chunk_id: h for h in vector_hits}
    by_keyword = {h.chunk_id: h for h in keyword.hits}
    ranked: list[tuple[UUID, float]]
    if strategy == "vector":
        ranked = [(h.chunk_id, h.similarity) for h in vector_hits]
    elif strategy == "keyword":
        ranked = [(h.chunk_id, h.score) for h in keyword.hits]
    else:
        ranked = rrf([list(by_vector), list(by_keyword)])
    clock.lap("fuse")

    rows: dict[UUID, tuple[Any, ...]]
    skipped: list[tuple[UUID, float]] = []
    if collapse:
        # Fetch every candidate (at most 2 x N rows), then keep the best k distinct ones.
        every = [chunk_id for chunk_id, _ in ranked]
        rows = {r[0]: r for r in conn.execute(_FETCH, (every,)).fetchall()}
        top, skipped = collapse_duplicates(
            ranked, k, document_of=lambda t: rows[t[0]][1], text_of=lambda t: str(rows[t[0]][7])
        )
    else:
        top = ranked[:k]
        rows = {r[0]: r for r in conn.execute(_FETCH, ([i for i, _ in top],)).fetchall()}
    ids = [chunk_id for chunk_id, _ in top]
    missing = [i for i in ids if i not in by_vector]
    sims = {i: h.similarity for i, h in by_vector.items()}
    sims.update(similarities(conn, question_vector, missing, embedder.model_id))
    clock.lap("fetch")

    chunks = []
    for rank, (chunk_id, score) in enumerate(top, 1):
        r = rows[chunk_id]
        v, kw = by_vector.get(chunk_id), by_keyword.get(chunk_id)
        chunks.append(
            RetrievedChunk(
                rank=rank,
                score=score,
                chunk_id=chunk_id,
                document_id=r[1],
                title=r[2],
                accident_number=r[3],
                chunk_config=r[4],
                chunk_index=r[5],
                section=r[6],
                text=r[7],
                page_start=r[8],
                page_end=r[9],
                spans=r[10],
                similarity=sims.get(chunk_id),
                vector_rank=v.rank if v else None,
                keyword_rank=kw.rank if kw else None,
                keyword_score=kw.score if kw else None,
            )
        )
    return RetrievalResult(
        question=question,
        strategy=strategy,
        config=config,
        k=k,
        index=index,
        embedding_model=embedder.model_id,
        chunks=chunks,
        vector_candidates=tuple(by_vector),
        keyword_candidates=tuple(by_keyword),
        keyword_stems=keyword.lexemes,
        keyword_and_matches=keyword.and_matches,
        timings_ms=clock.total(),
        collapse=collapse,
        collapsed=tuple(chunk_id for chunk_id, _ in skipped),
    )
