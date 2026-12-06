"""Keyword search with Postgres full-text search (DECISIONS.md D-022).

Query: the question's stems (lexemes from `to_tsvector('english', question)`),
joined with OR. An AND query (every word must appear) often finds nothing for
a natural question; with OR, ranking decides. Building the query from lexemes
also means characters like & | ! : in a question can never cause a syntax error,
and a question made only of stopwords simply finds nothing.

Ranking: each chunk scores the sum of the IDF of the question stems it contains
(IDF = inverse document frequency: a stem found in few chunks of the preset
weighs more). Ties are broken by `ts_rank_cd(tsv, query, 1)`, then chunk id.
Why not `ts_rank_cd` alone (the first plan): it has no IDF. Measured on the 5
sample reports, "Why did the engine of N97HA lose power during the flight?"
put none of the 3 chunks with N97HA in the top 8, because common words
(flight, engine) outweighed the one rare word. Known limits: term frequency and
chunk length are ignored (unlike full BM25), and IDF is computed over the whole
preset, not over a document filter.

The AND form (`websearch_to_tsquery`) is also run and its match count is
returned and logged, so Phase 6 can report how often it would have found nothing.
"""

from __future__ import annotations

import logging
from collections.abc import Sequence
from dataclasses import dataclass
from uuid import UUID

from psycopg import sql

from app.ingestion.store import Conn
from app.retrieval.models import ChunkConfig, config_literal

log = logging.getLogger(__name__)

TS_CONFIG = "english"  # must match the generated chunks.tsv column (migration 002)


@dataclass(frozen=True, slots=True)
class KeywordHit:
    chunk_id: UUID
    rank: int  # 1 = best
    score: float  # sum of IDF of the matched stems
    ts_rank: float  # ts_rank_cd(tsv, OR query, 1): tie-breaker, kept for diagnostics
    matched: tuple[str, ...]  # question stems found in this chunk


@dataclass(frozen=True, slots=True)
class KeywordResult:
    hits: list[KeywordHit]
    lexemes: tuple[str, ...]  # the question's stems
    and_matches: int  # chunks that contain ALL stems (websearch_to_tsquery)


def tsquery_term(lexeme: str) -> str:
    """One lexeme as a quoted tsquery operand: quotes and backslashes are doubled."""
    return "'" + lexeme.replace("\\", "\\\\").replace("'", "''") + "'"


def or_query(lexemes: Sequence[str]) -> str | None:
    """'a' | 'b' | 'c', or None when there is nothing to search for."""
    return " | ".join(tsquery_term(x) for x in lexemes) or None


def question_lexemes(conn: Conn, question: str) -> tuple[str, ...]:
    rows = conn.execute(
        "SELECT lexeme FROM unnest(to_tsvector(%s::regconfig, %s)) ORDER BY lexeme",
        (TS_CONFIG, question),
    ).fetchall()
    return tuple(str(r[0]) for r in rows)


_SEARCH = """
WITH q AS (
  SELECT u.lex, u.term::tsquery AS t
  FROM unnest(%(lex)s::text[], %(terms)s::text[]) AS u(lex, term)
), n AS (
  SELECT count(*)::float8 AS n FROM chunks WHERE chunk_config = {cfg}
), w AS (
  SELECT q.lex, q.t, ln(1 + (n.n - d.df + 0.5) / (d.df + 0.5)) AS idf
  FROM q CROSS JOIN n
  CROSS JOIN LATERAL (
    SELECT count(*)::float8 AS df FROM chunks WHERE chunk_config = {cfg} AND tsv @@ q.t
  ) AS d
), m AS (
  SELECT c.id, round(sum(w.idf)::numeric, 9)::float8 AS score,
         array_agg(w.lex ORDER BY w.lex) AS matched
  FROM chunks c JOIN w ON c.tsv @@ w.t
  WHERE c.chunk_config = {cfg}
    AND (%(docs)s::uuid[] IS NULL OR c.document_id = ANY(%(docs)s::uuid[]))
  GROUP BY c.id
)
SELECT m.id, m.score, ts_rank_cd(c.tsv, %(orq)s::tsquery, 1) AS tsr, m.matched
FROM m JOIN chunks c ON c.id = m.id
ORDER BY m.score DESC, tsr DESC, m.id
LIMIT %(limit)s
"""

_AND_COUNT = """
SELECT count(*) FROM chunks
WHERE chunk_config = {cfg}
  AND (%(docs)s::uuid[] IS NULL OR document_id = ANY(%(docs)s::uuid[]))
  AND tsv @@ websearch_to_tsquery(%(ts)s::regconfig, %(question)s)
"""


def keyword_search(
    conn: Conn,
    question: str,
    *,
    config: ChunkConfig,
    limit: int,
    document_ids: Sequence[UUID] | None = None,
) -> KeywordResult:
    cfg = config_literal(config)
    if limit < 1:
        raise ValueError("limit must be at least 1")
    docs = list(document_ids) if document_ids is not None else None
    lexemes = question_lexemes(conn, question)
    and_row = conn.execute(
        sql.SQL(_AND_COUNT).format(cfg=cfg),
        {"docs": docs, "ts": TS_CONFIG, "question": question},
    ).fetchone()
    and_matches = int(and_row[0]) if and_row else 0
    orq = or_query(lexemes)
    hits: list[KeywordHit] = []
    if orq is not None:
        rows = conn.execute(
            sql.SQL(_SEARCH).format(cfg=cfg),
            {
                "lex": list(lexemes),
                "terms": [tsquery_term(x) for x in lexemes],
                "docs": docs,
                "orq": orq,
                "limit": limit,
            },
        ).fetchall()
        hits = [
            KeywordHit(row[0], rank, float(row[1]), float(row[2]), tuple(row[3]))
            for rank, row in enumerate(rows, 1)
        ]
    log.info(
        "keyword search (%s): %d stems, OR hits %d (limit %d), AND matches %d",
        config,
        len(lexemes),
        len(hits),
        limit,
        and_matches,
    )
    return KeywordResult(hits=hits, lexemes=lexemes, and_matches=and_matches)
