"""Disk cache for embeddings, so a second run costs 0 API requests.

Key: (model, dimensions, task type, sha256 of the exact text). Value: the RAW
provider vector (float32 bytes, the same precision pgvector stores).
Normalization happens later in `Embedder`, so it can change without new calls.
SQLite is in Python's standard library: one local file, no server.
"""

from __future__ import annotations

import hashlib
import sqlite3
from array import array
from collections.abc import Sequence
from pathlib import Path

from app.embedding.base import RawEmbedder, TaskType, Vector

DEFAULT_CACHE_PATH = Path(__file__).resolve().parents[3] / "data" / "cache" / "embeddings.sqlite"


def text_hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


class EmbeddingCache:
    def __init__(self, path: Path = DEFAULT_CACHE_PATH) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(path)
        self.conn.execute(
            "CREATE TABLE IF NOT EXISTS embeddings ("
            " model TEXT NOT NULL, dimensions INTEGER NOT NULL, task_type TEXT NOT NULL,"
            " text_sha256 TEXT NOT NULL, vector BLOB NOT NULL,"
            " created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,"
            " PRIMARY KEY (model, dimensions, task_type, text_sha256))"
        )
        self.conn.commit()

    def get_many(
        self, model: str, dimensions: int, task_type: str, hashes: Sequence[str]
    ) -> dict[str, Vector]:
        found: dict[str, Vector] = {}
        for h in set(hashes):
            row = self.conn.execute(
                "SELECT vector FROM embeddings"
                " WHERE model = ? AND dimensions = ? AND task_type = ? AND text_sha256 = ?",
                (model, dimensions, task_type, h),
            ).fetchone()
            if row is not None:
                found[h] = list(array("f", row[0]))
        return found

    def put_many(
        self, model: str, dimensions: int, task_type: str, items: dict[str, Vector]
    ) -> None:
        self.conn.executemany(
            "INSERT OR REPLACE INTO embeddings"
            " (model, dimensions, task_type, text_sha256, vector) VALUES (?, ?, ?, ?, ?)",
            [(model, dimensions, task_type, h, array("f", v).tobytes()) for h, v in items.items()],
        )
        self.conn.commit()

    def count(self) -> int:
        row = self.conn.execute("SELECT count(*) FROM embeddings").fetchone()
        return int(row[0])

    def close(self) -> None:
        self.conn.close()


class CachedEmbedder:
    """A RawEmbedder that asks `inner` only for texts not in the cache."""

    def __init__(self, inner: RawEmbedder, cache: EmbeddingCache) -> None:
        self.inner = inner
        self.cache = cache
        self.model = inner.model
        self.dimensions = inner.dimensions
        self.hits = 0
        self.misses = 0

    def embed_raw(self, texts: Sequence[str], task_type: TaskType) -> list[Vector]:
        hashes = [text_hash(t) for t in texts]
        found = self.cache.get_many(self.model, self.dimensions, task_type, hashes)
        missing: dict[str, str] = {}  # hash -> text, each unique text sent once
        for h, t in zip(hashes, texts, strict=True):
            if h not in found:
                missing.setdefault(h, t)
        self.hits += len(texts) - sum(h not in found for h in hashes)
        self.misses += len(missing)
        if missing:
            vectors = self.inner.embed_raw(list(missing.values()), task_type)
            new = dict(zip(missing.keys(), vectors, strict=True))
            self.cache.put_many(self.model, self.dimensions, task_type, new)
            # Re-read so callers always get the same float32 values, cached or not.
            found |= self.cache.get_many(self.model, self.dimensions, task_type, list(new))
        return [found[h] for h in hashes]
