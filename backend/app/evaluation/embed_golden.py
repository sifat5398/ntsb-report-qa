"""Embed the golden questions as RETRIEVAL_QUERY vectors, into the disk cache (D-030).

Retrieval is measured later from these cached vectors, so the evaluation itself
costs no embedding quota. Every question goes through Embedder.embed_query, the
same call retrieve() makes, so the cache key (model, dimensions, RETRIEVAL_QUERY,
sha256 of the exact question text) is the one retrieval will look up.

Embedding a test question is not tuning: nothing here scores, ranks or prints
anything but counts. Used by scripts/embed_golden.py.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from app.embedding.base import Embedder
from app.embedding.cache import EmbeddingCache, text_hash
from app.evaluation.golden import GoldenQuestion

TASK_TYPE = "RETRIEVAL_QUERY"
# Same rule as scripts/ask.py (D-029): a retried attempt also counts toward the cap.
RETRY_SLACK = 3


@dataclass(frozen=True, slots=True)
class CacheCount:
    split: str
    questions: int
    cached: int

    @property
    def new(self) -> int:
        return self.questions - self.cached


def is_cached(cache: EmbeddingCache, model: str, dimensions: int, question: str) -> bool:
    h = text_hash(question)
    return h in cache.get_many(model, dimensions, TASK_TYPE, [h])


def count_cached(
    questions: Sequence[GoldenQuestion], cache: EmbeddingCache, model: str, dimensions: int
) -> list[CacheCount]:
    """Per split, how many question texts already have a RETRIEVAL_QUERY vector. Reads the
    cache only: no embedder is involved, so nothing can be sent."""
    out = []
    for split in ("dev", "test"):
        group = [q for q in questions if q.split == split]
        cached = sum(is_cached(cache, model, dimensions, q.question) for q in group)
        out.append(CacheCount(split, len(group), cached))
    return out


def unique_new_texts(
    questions: Sequence[GoldenQuestion], cache: EmbeddingCache, model: str, dimensions: int
) -> int:
    """Texts the run will send: unique question texts without a cached query vector."""
    texts = {q.question for q in questions}
    return sum(not is_cached(cache, model, dimensions, t) for t in texts)


def default_cap(new_texts: int) -> int:
    """HTTP-call cap: one text per call, plus retry slack; 0 when nothing is new."""
    return new_texts + RETRY_SLACK if new_texts else 0


def embed_all(questions: Sequence[GoldenQuestion], embedder: Embedder) -> int:
    """embed_query every question, in id order. Cached ones cost nothing. Returns the
    number of questions done; caps and budget errors propagate, and every vector
    received before them is already in the cache."""
    done = 0
    for q in sorted(questions, key=lambda q: q.id):
        embedder.embed_query(q.question)
        done += 1
    return done
