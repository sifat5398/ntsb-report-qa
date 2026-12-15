"""Disk cache for answer-model replies (CLAUDE.md: every model call in evaluation
is cached, so reruns are free and repeatable; D-029).

Key: sha256 of (model, generation settings, schema version, system prompt, user
prompt). Value: the raw reply text and token counts. Every reply is stored,
including invalid ones, so a rerun replays exactly what the model said.
SQLite file in data/cache/ (git-ignored).
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
from pathlib import Path

from app.generation.model import AnswerModel, JsonSchema, ModelReply
from app.generation.output import SCHEMA_VERSION

DEFAULT_ANSWER_CACHE = Path(__file__).resolve().parents[3] / "data" / "cache" / "answers.sqlite"
# Rerank replies (D-030b c2, D-032): a separate file, the same table and key scheme.
DEFAULT_RERANK_CACHE = DEFAULT_ANSWER_CACHE.with_name("rerank.sqlite")


def cache_key(
    model: str,
    settings: str,
    system: str,
    prompt: str,
    schema_version: str = SCHEMA_VERSION,
    salt: str = "",
) -> str:
    """`schema_version` defaults to the answer schema, so answer keys never change; the
    reranker (D-030b c2) passes its own and keeps its replies in a separate file.
    `salt` (Day 4: "repeat=1".."repeat=3") gives each repeat its own entries; empty, the
    key is exactly the old one, so every existing cache entry stays valid."""
    parts = [model, settings, schema_version, system, prompt]
    payload = json.dumps([*parts, salt] if salt else parts)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


class AnswerCache:
    def __init__(self, path: Path = DEFAULT_ANSWER_CACHE) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(path)
        self.conn.execute(
            "CREATE TABLE IF NOT EXISTS answers ("
            " key TEXT PRIMARY KEY, model TEXT NOT NULL, text TEXT NOT NULL,"
            " tokens_in INTEGER, tokens_out INTEGER, finish_reason TEXT,"
            " created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP)"
        )
        self.conn.commit()

    def get(self, key: str) -> ModelReply | None:
        row = self.conn.execute(
            "SELECT model, text, tokens_in, tokens_out, finish_reason FROM answers WHERE key = ?",
            (key,),
        ).fetchone()
        if row is None:
            return None
        return ModelReply(row[1], row[0], row[2], row[3], cached=True, finish_reason=row[4])

    def put(self, key: str, reply: ModelReply) -> None:
        self.conn.execute(
            "INSERT OR REPLACE INTO answers"
            " (key, model, text, tokens_in, tokens_out, finish_reason) VALUES (?, ?, ?, ?, ?, ?)",
            (key, reply.model, reply.text, reply.tokens_in, reply.tokens_out, reply.finish_reason),
        )
        self.conn.commit()

    def close(self) -> None:
        self.conn.close()


class CachedAnswerModel:
    """An AnswerModel that calls `inner` only on a cache miss."""

    def __init__(
        self,
        inner: AnswerModel,
        cache: AnswerCache,
        settings: str = "",
        schema_version: str = SCHEMA_VERSION,
        salt: str = "",
    ) -> None:
        self.inner = inner
        self.cache = cache
        self.settings = settings
        self.schema_version = schema_version
        self.salt = salt
        self.hits = 0
        self.misses = 0

    @property
    def model_id(self) -> str:
        return self.inner.model_id

    def key(self, system: str, prompt: str) -> str:
        return cache_key(
            self.model_id, self.settings, system, prompt, self.schema_version, self.salt
        )

    def generate(self, system: str, prompt: str, schema: JsonSchema) -> ModelReply:
        key = self.key(system, prompt)
        found = self.cache.get(key)
        if found is not None:
            self.hits += 1
            return found
        self.misses += 1
        reply = self.inner.generate(system, prompt, schema)
        self.cache.put(key, reply)
        return reply
