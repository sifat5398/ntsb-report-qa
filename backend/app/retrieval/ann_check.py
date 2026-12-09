"""HNSW versus exact vector search on the real corpus (DECISIONS.md D-024).

The pieces `scripts/ann_vs_exact.py` needs, kept here so they are typed and tested:
- `read_questions`: the committed questions file (question + expected accident numbers).
- `compare`: recall@k of the exact top-k found by HNSW, optionally leaving out
  the query's own chunk (stored chunk vectors used as queries).
- `summarize` and `verdict`: the pass rule, fixed before any result was seen.
- `explain` and `plan_matches`: prove that "exact" scans without an index and
  "hnsw" uses the preset's HNSW index.

recall@k = |HNSW top-k  intersect  exact top-k| / |exact top-k|. Both lists have
k rows, so this is also the top-k overlap.
"""

from __future__ import annotations

import csv
import re
import statistics
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from uuid import UUID

from psycopg import sql

from app.embedding.base import Vector
from app.ingestion.store import Conn, to_pgvector
from app.retrieval.models import ChunkConfig
from app.retrieval.vector import VectorHit, VectorIndex, session_settings, vector_query

# Pass rule (D-024), agreed with the owner before any result: per preset, on the
# real questions. k -> (minimum mean recall, minimum recall of any one query).
PASS_RULE: dict[int, tuple[float, float | None]] = {10: (0.99, 0.90), 50: (0.98, None)}
# A missed chunk whose similarity is within this of the exact rank-k chunk was
# on the edge of the top-k: swapping it for another costs almost nothing.
NEAR_TIE = 0.001

_ACCIDENT_NUMBER = re.compile(r"^[A-Z]{3}\d{2}[A-Z]{2}\d{3}[A-Z]?$")
_VECTOR_LITERAL = re.compile(r"'\[[^\]]*\]'")


@dataclass(frozen=True, slots=True)
class Question:
    text: str
    expected: tuple[str, ...]  # accident numbers; empty for an off-topic question


def read_questions(path: Path) -> list[Question]:
    """CSV with columns `question` and `expected` (accident numbers joined by ';')."""
    with path.open(newline="", encoding="utf-8") as f:
        reader = csv.DictReader(f)
        if reader.fieldnames != ["question", "expected"]:
            raise ValueError(f"{path}: header must be question,expected; got {reader.fieldnames}")
        questions: list[Question] = []
        for line, row in enumerate(reader, 2):
            text = (row["question"] or "").strip()
            if not text:
                raise ValueError(f"{path}:{line}: empty question")
            expected = tuple(n.strip() for n in (row["expected"] or "").split(";") if n.strip())
            bad = [n for n in expected if not _ACCIDENT_NUMBER.match(n)]
            if bad:
                raise ValueError(f"{path}:{line}: not an accident number: {bad}")
            questions.append(Question(text, expected))
    texts = [q.text for q in questions]
    if len(set(texts)) != len(texts):
        raise ValueError(f"{path}: duplicate questions")
    return questions


@dataclass(frozen=True, slots=True)
class Comparison:
    recall: float
    misses: int
    near_ties: int  # misses that sat within NEAR_TIE of the exact rank-k similarity


def compare(
    exact: Sequence[VectorHit],
    hnsw: Sequence[VectorHit],
    k: int,
    *,
    exclude: UUID | None = None,
) -> Comparison:
    """How many of the exact top-k HNSW also returned in its top-k.

    `exclude` drops one chunk from both lists before cutting at k (a stored chunk
    vector used as the query always finds itself first). Ask both searches for
    k + 1 rows when excluding.
    """
    ex = [h for h in exact if h.chunk_id != exclude][:k]
    hn = [h for h in hnsw if h.chunk_id != exclude][:k]
    if len(ex) < k:
        raise ValueError(f"exact search returned {len(ex)} rows, fewer than k={k}")
    found = {h.chunk_id for h in hn}
    missed = [h for h in ex if h.chunk_id not in found]
    edge = ex[-1].similarity
    near = sum(1 for h in missed if h.similarity - edge <= NEAR_TIE)
    return Comparison((k - len(missed)) / k, len(missed), near)


@dataclass(frozen=True, slots=True)
class Summary:
    k: int
    queries: int
    mean: float
    min: float
    below_one: int  # queries with at least one miss
    misses: int
    near_ties: int


def summarize(k: int, results: Sequence[Comparison]) -> Summary:
    if not results:
        raise ValueError("no queries")
    recalls = [r.recall for r in results]
    return Summary(
        k=k,
        queries=len(results),
        mean=statistics.fmean(recalls),
        min=min(recalls),
        below_one=sum(1 for r in recalls if r < 1.0),
        misses=sum(r.misses for r in results),
        near_ties=sum(r.near_ties for r in results),
    )


def verdict(summaries: Sequence[Summary]) -> tuple[bool, list[str]]:
    """Apply PASS_RULE to one preset's summaries. Returns (passed, reasons)."""
    by_k = {s.k: s for s in summaries}
    reasons: list[str] = []
    for k, (min_mean, min_query) in PASS_RULE.items():
        s = by_k.get(k)
        if s is None:
            reasons.append(f"k={k}: not measured")
            continue
        if s.mean < min_mean:
            reasons.append(f"k={k}: mean recall {s.mean:.4f} < {min_mean}")
        if min_query is not None and s.min < min_query:
            reasons.append(f"k={k}: min recall {s.min:.4f} < {min_query}")
    return not reasons, reasons


def explain(
    conn: Conn,
    question: Vector,
    *,
    config: ChunkConfig,
    model_id: str,
    limit: int,
    index: VectorIndex,
    ef_search: int | None = None,
) -> str:
    """EXPLAIN of the exact SQL and session settings `vector_search` runs."""
    params = {"q": to_pgvector(question), "model": model_id, "docs": None, "limit": limit}
    with conn.transaction():
        for statement in session_settings(index, limit, ef_search):
            conn.execute(statement)
        rows = conn.execute(sql.SQL("EXPLAIN ") + vector_query(config), params).fetchall()
    plan = "\n".join(str(r[0]) for r in rows)
    return _VECTOR_LITERAL.sub("'[query vector]'", plan)  # 768 numbers are noise in a plan


def plan_matches(plan: str, config: ChunkConfig, index: VectorIndex) -> bool:
    """hnsw: the plan scans the preset's HNSW index. exact: it uses no index at all."""
    if index == "auto":
        raise ValueError("'auto' lets Postgres choose; only a forced path has a required plan")
    if index == "hnsw":
        return f"Index Scan using chunks_embedding_hnsw_{config}" in plan
    return "Index" not in plan and "Seq Scan on chunks" in plan
