"""Shared setup for integration tests (they talk to a REAL Postgres, never mocks).

Safety rules (DECISIONS.md D-021):
- TEST_DATABASE_URL must be set, or the tests FAIL (they never skip), so CI
  cannot pass by accident. `make test-int` sets a local default.
- The database name must end in "_test". Tests create and empty tables, so they
  must never run against the dev database (ntsb_rag) or production.
- The test database is created if it does not exist yet.
"""

import os

import pytest
from db_helpers import ensure_database


@pytest.fixture(scope="session")
def db_url() -> str:
    url = os.environ.get("TEST_DATABASE_URL")
    if not url:
        pytest.fail("TEST_DATABASE_URL is not set. Run: make db-up && make test-int")
    try:
        ensure_database(url)
    except ValueError as exc:
        pytest.fail(str(exc))
    return url
