"""A deterministic, offline embedder for tests and CI (no network, no key).

The vector depends ONLY on the text (not on the task type), so a query that
equals a document's text finds that document at distance 0. Raw vectors are
deliberately NOT unit length, like Gemini's truncated vectors.
"""

from __future__ import annotations

import hashlib
import random
from collections.abc import Sequence

from app.embedding.base import EmbeddingError, TaskType, Vector


class FakeEmbedder:
    def __init__(self, dimensions: int = 768, *, fail_after_requests: int | None = None) -> None:
        self.model = "fake-embedding"
        self.dimensions = dimensions
        self.fail_after_requests = fail_after_requests
        self.requests = 0  # one call to embed_raw = one "request"
        self.texts_embedded = 0
        self.task_types: list[TaskType] = []

    @property
    def requests_sent(self) -> int:  # same name as GeminiEmbedder's counter
        return self.requests

    def embed_raw(self, texts: Sequence[str], task_type: TaskType) -> list[Vector]:
        if self.fail_after_requests is not None and self.requests >= self.fail_after_requests:
            raise EmbeddingError("FakeEmbedder: simulated failure")
        self.requests += 1
        self.texts_embedded += len(texts)
        self.task_types.append(task_type)
        return [self._vector(t) for t in texts]

    def _vector(self, text: str) -> Vector:
        seed = int.from_bytes(hashlib.sha256(text.encode()).digest()[:8], "big")
        rng = random.Random(seed)
        return [rng.gauss(0.0, 0.05) for _ in range(self.dimensions)]
