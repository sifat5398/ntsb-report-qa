"""Building the OR tsquery from lexemes (pure string work; Postgres checks are in integration)."""

import pytest

from app.retrieval.keyword import or_query, tsquery_term
from app.retrieval.models import config_literal


def test_terms_are_quoted_and_joined_with_or() -> None:
    assert or_query(["engin", "n97ha", "power"]) == "'engin' | 'n97ha' | 'power'"


def test_no_lexemes_gives_no_query() -> None:
    assert or_query([]) is None


def test_quotes_and_backslashes_are_doubled() -> None:
    assert tsquery_term("it's") == "'it''s'"
    assert tsquery_term("a\\b") == "'a\\\\b'"


def test_operators_stay_inside_the_quotes() -> None:
    assert tsquery_term("a|b&!c:*") == "'a|b&!c:*'"


@pytest.mark.parametrize("bad", ["medium", "small'; DROP TABLE chunks; --", ""])
def test_unknown_chunk_config_is_refused(bad: str) -> None:
    with pytest.raises(ValueError, match="Unknown chunk config"):
        config_literal(bad)
