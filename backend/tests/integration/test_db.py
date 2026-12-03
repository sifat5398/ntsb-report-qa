"""Integration test: talks to a REAL Postgres with the pgvector extension.

Run with:  TEST_DATABASE_URL=postgresql://... make test-int
It fails loudly (it does not skip) if the database is missing, so CI cannot pass by accident.
"""

import os

import psycopg
import pytest

pytestmark = pytest.mark.integration


def _url() -> str:
    url = os.environ.get("TEST_DATABASE_URL")
    if not url:
        pytest.fail("TEST_DATABASE_URL is not set. Start the DB (make db-up) and export it.")
    return url


def test_pgvector_extension_loads_and_distance_works() -> None:
    with psycopg.connect(_url(), autocommit=True) as conn:
        conn.execute("CREATE EXTENSION IF NOT EXISTS vector")
        row = conn.execute("SELECT '[1,2,3]'::vector <=> '[1,2,3]'::vector").fetchone()
        assert row is not None
        assert row[0] == pytest.approx(0.0)


def test_full_text_search_available() -> None:
    with psycopg.connect(_url(), autocommit=True) as conn:
        row = conn.execute(
            "SELECT to_tsvector('english', 'fuel exhaustion on approach') "
            "@@ plainto_tsquery('english', 'fuel exhaustion')"
        ).fetchone()
        assert row is not None
        assert row[0] is True
