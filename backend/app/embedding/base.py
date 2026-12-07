"""Embedding interface and the ONE place where vectors are L2-normalized.

Two layers:
- A `RawEmbedder` (Gemini, the fake, or the disk cache wrapping one) returns
  vectors exactly as the provider gives them. The cache stores these raw
  vectors, so changing normalization never costs a new API call.
- `Embedder` wraps a RawEmbedder, picks the task type, and normalizes every
  vector to length 1, for documents AND queries.

Why normalize: gemini-embedding-001 vectors cut to 768 dimensions are not
unit length (Google: "you must manually normalize non-3072 dimensions").
Unit vectors give similarity scores in a fixed range, which the Phase 5
"I don't know" threshold depends on, and make dot product equal cosine.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from typing import Literal, Protocol

Vector = list[float]
TaskType = Literal["RETRIEVAL_DOCUMENT", "RETRIEVAL_QUERY"]


class EmbeddingError(Exception):
    """An embedding request failed. Messages never contain the API key."""


class RequestBudgetExceeded(EmbeddingError):
    """The per-run request cap was reached. Safe to stop: ingestion resumes later."""


class DailyQuotaExceeded(EmbeddingError):
    """The provider's daily quota is used up. Retrying today will not help."""


class DailyBudgetExceeded(DailyQuotaExceeded):
    """OUR daily text budget (below Google's limit) is used up. Resume tomorrow."""


class RawEmbedder(Protocol):
    model: str
    dimensions: int

    def embed_raw(self, texts: Sequence[str], task_type: TaskType) -> list[Vector]:
        """One vector per text, in order, NOT normalized."""
        ...


def normalize(vector: Sequence[float]) -> Vector:
    norm = math.sqrt(sum(x * x for x in vector))
    if norm == 0.0 or not math.isfinite(norm):
        raise EmbeddingError("Cannot normalize a zero or non-finite vector")
    return [x / norm for x in vector]


def model_id(raw: RawEmbedder) -> str:
    """Stored in chunks.embedding_model, e.g. 'gemini-embedding-001@768'."""
    return f"{raw.model}@{raw.dimensions}"


class Embedder:
    def __init__(self, raw: RawEmbedder) -> None:
        self.raw = raw
        self.model_id = model_id(raw)

    def _embed(self, texts: Sequence[str], task_type: TaskType) -> list[Vector]:
        vectors = self.raw.embed_raw(texts, task_type)
        if len(vectors) != len(texts):
            raise EmbeddingError(f"Expected {len(texts)} vectors, got {len(vectors)}")
        for v in vectors:
            if len(v) != self.raw.dimensions:
                raise EmbeddingError(f"Expected {self.raw.dimensions} dimensions, got {len(v)}")
        return [normalize(v) for v in vectors]

    def embed_documents(self, texts: Sequence[str]) -> list[Vector]:
        return self._embed(texts, "RETRIEVAL_DOCUMENT") if texts else []

    def embed_query(self, text: str) -> Vector:
        return self._embed([text], "RETRIEVAL_QUERY")[0]
