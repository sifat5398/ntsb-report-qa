"""Keyword search against a REAL Postgres (no embeddings needed)."""

from collections.abc import Iterator

import psycopg
import pytest
from corpus import chunk_ids, save_texts

from app.ingestion.store import Conn
from app.retrieval.keyword import keyword_search, or_query, question_lexemes

pytestmark = pytest.mark.integration

QUESTION = "Why did the engine of N97HA lose power during the flight?"
# Common words are common, as in real reports (on the 5 samples, 'flight' is in
# 99 of 192 small chunks): every chunk mentions the flight, half mention engine
# power, and the distractors repeat those words to win any count-based ranking.
DISTRACTOR = "The engine lost power during the flight. Engine power was low. The engine failed."
FILLER = "The flight continued in clear weather with light wind."
TARGET = "Registration N97HA. The engine was examined after the accident."


@pytest.fixture
def conn(migrated_db: str) -> Iterator[Conn]:
    with psycopg.connect(migrated_db, autocommit=True) as c:
        yield c


def test_rare_token_chunk_ranks_first_among_chunks_with_the_common_words(conn: Conn) -> None:
    texts = [DISTRACTOR] * 20 + [FILLER] * 19 + [TARGET]
    doc = save_texts(conn, "REPORT1", texts, section="History of Flight")
    target_id = chunk_ids(conn, doc)[-1]

    result = keyword_search(conn, QUESTION, config="small", limit=10)
    print(f"\nstems: {result.lexemes}")
    for hit in result.hits[:3]:
        print(f"  rank {hit.rank}: score {hit.score:.3f} ts_rank {hit.ts_rank:.3f} {hit.matched}")
    assert result.hits[0].chunk_id == target_id
    assert result.hits[0].score > result.hits[1].score  # a clear win, not a tie-break

    # Why IDF: ranking by ts_rank_cd alone (the first plan) does NOT put it first.
    orq = or_query(result.lexemes)
    row = conn.execute(
        "SELECT id FROM chunks ORDER BY ts_rank_cd(tsv, %s::tsquery, 1) DESC, id LIMIT 1", (orq,)
    ).fetchone()
    assert row is not None and row[0] != target_id


def test_punctuation_and_operators_in_the_question_never_break_the_query(conn: Conn) -> None:
    doc = save_texts(conn, "REPORT1", [FILLER, TARGET])
    target_id = chunk_ids(conn, doc)[-1]
    for question in [
        "N97HA & | ! : * <-> (engine)",
        "N97HA's engine? 'quoted' \\backslash\\ \"double\"",
        "N97HA:* & !!",
    ]:
        result = keyword_search(conn, question, config="small", limit=5)
        assert result.hits[0].chunk_id == target_id, question


def test_stopword_only_question_finds_nothing_without_error(conn: Conn) -> None:
    save_texts(conn, "REPORT1", [FILLER, TARGET])
    result = keyword_search(conn, "What was it? Why was it there?", config="small", limit=5)
    assert (result.lexemes, result.hits, result.and_matches) == ((), [], 0)


def test_and_query_is_counted_and_often_finds_nothing(conn: Conn) -> None:
    save_texts(conn, "REPORT1", [DISTRACTOR, FILLER, TARGET])
    result = keyword_search(conn, QUESTION, config="small", limit=5)
    # No chunk contains every stem (e.g. 'lose'), so AND finds nothing; OR still ranks.
    assert result.and_matches == 0
    assert len(result.hits) == 3
    both = keyword_search(conn, "engine power", config="small", limit=5)
    assert both.and_matches == 1


def test_only_the_requested_preset_is_searched(conn: Conn) -> None:
    doc = save_texts(conn, "REPORT1", [FILLER, TARGET], configs=("small", "large"))
    for config in ("small", "large"):
        result = keyword_search(conn, "N97HA engine", config=config, limit=10)
        # Same text in both presets, different chunk rows: only this preset's row is found.
        assert [h.chunk_id for h in result.hits] == [chunk_ids(conn, doc, config)[1]]


def test_document_filter(conn: Conn) -> None:
    first = save_texts(conn, "REPORT1", [TARGET])
    second = save_texts(conn, "REPORT2", [DISTRACTOR])
    result = keyword_search(conn, QUESTION, config="small", limit=10, document_ids=[second])
    assert [h.chunk_id for h in result.hits] == chunk_ids(conn, second)
    assert chunk_ids(conn, first)[0] not in {h.chunk_id for h in result.hits}
    assert keyword_search(conn, QUESTION, config="small", limit=10, document_ids=[]).hits == []


def test_quoted_terms_survive_postgres_parsing(conn: Conn) -> None:
    lexemes = ["it's", "a\\b", "x|y&z", "plain"]
    orq = or_query(lexemes)
    row = conn.execute(
        "SELECT array_to_tsvector(%s::text[]) @@ %s::tsquery, numnode(%s::tsquery)",
        (lexemes[:1], orq, orq),
    ).fetchone()
    assert row == (True, 2 * len(lexemes) - 1)  # 4 operands + 3 OR operators


def test_question_stems_come_from_the_same_english_config(conn: Conn) -> None:
    assert question_lexemes(conn, QUESTION) == ("engin", "flight", "lose", "n97ha", "power")


def test_ties_are_deterministic(conn: Conn) -> None:
    save_texts(conn, "REPORT1", [DISTRACTOR] * 6)
    first = keyword_search(conn, QUESTION, config="small", limit=6)
    second = keyword_search(conn, QUESTION, config="small", limit=6)
    assert [h.chunk_id for h in first.hits] == [h.chunk_id for h in second.hits]
    assert [h.chunk_id for h in first.hits] == sorted(h.chunk_id for h in first.hits)
