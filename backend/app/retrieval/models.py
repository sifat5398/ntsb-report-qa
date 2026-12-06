"""Shared retrieval types."""

from __future__ import annotations

from typing import Literal, get_args

from psycopg import sql

ChunkConfig = Literal["small", "large"]
CHUNK_CONFIGS: tuple[ChunkConfig, ...] = get_args(ChunkConfig)


def config_literal(config: str) -> sql.Literal:
    """The preset as an SQL literal (never a parameter).

    Only 'small' / 'large' are accepted. A literal lets Postgres match the
    partial HNSW index of that preset even in a prepared (generic) plan (D-022).
    """
    if config not in CHUNK_CONFIGS:
        raise ValueError(f"Unknown chunk config {config!r}; use one of {CHUNK_CONFIGS}")
    return sql.Literal(config)
