"""Integration test: talks to a REAL Postgres with the pgvector extension.

Run with:  make db-up && make test-int
The `db_url` fixture (conftest.py) fails loudly if TEST_DATABASE_URL is missing
and refuses any database whose name does not end in "_test".
"""

import psycopg
import pytest
from db_helpers import check_test_url

pytestmark = pytest.mark.integration


def test_pgvector_extension_loads_and_distance_works(db_url: str) -> None:
    with psycopg.connect(db_url, autocommit=True) as conn:
        conn.execute("CREATE EXTENSION IF NOT EXISTS vector")
        row = conn.execute("SELECT '[1,2,3]'::vector <=> '[1,2,3]'::vector").fetchone()
        assert row is not None
        assert row[0] == pytest.approx(0.0)


def test_full_text_search_available(db_url: str) -> None:
    with psycopg.connect(db_url, autocommit=True) as conn:
        row = conn.execute(
            "SELECT to_tsvector('english', 'fuel exhaustion on approach') "
            "@@ plainto_tsquery('english', 'fuel exhaustion')"
        ).fetchone()
        assert row is not None
        assert row[0] is True


@pytest.mark.parametrize(
    "url",
    [
        "postgresql://postgres:postgres@localhost:5432/ntsb_rag",
        "postgresql://postgres:postgres@localhost:5432/test_ntsb_rag",
        "postgresql://postgres:postgres@localhost:5432/",
    ],
)
def test_non_test_database_is_refused(url: str) -> None:
    with pytest.raises(ValueError, match="must end in '_test'"):
        check_test_url(url)


def test_test_database_name_is_accepted() -> None:
    url = "postgresql://postgres:postgres@localhost:5432/ntsb_rag_test"
    assert check_test_url(url) == "ntsb_rag_test"
