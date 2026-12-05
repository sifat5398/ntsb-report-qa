"""Safety helpers for the integration test database (see conftest.py, D-021)."""

import psycopg
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict, make_conninfo

TEST_DB_SUFFIX = "_test"


def check_test_url(url: str) -> str:
    """Return the database name, or raise ValueError if it is not a test database."""
    name = str(conninfo_to_dict(url).get("dbname") or "")
    if not name.endswith(TEST_DB_SUFFIX):
        raise ValueError(
            f"Refusing to run integration tests on database {name!r}: "
            f"its name must end in {TEST_DB_SUFFIX!r}."
        )
    return name


def ensure_database(url: str) -> None:
    """Create the test database if it is missing (connects to the 'postgres' DB)."""
    name = check_test_url(url)
    admin_url = make_conninfo(url, dbname="postgres")
    with psycopg.connect(admin_url, autocommit=True) as conn:
        exists = conn.execute("SELECT 1 FROM pg_database WHERE datname = %s", (name,)).fetchone()
        if exists is None:
            conn.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))


def reset_schema(url: str) -> None:
    """Drop everything in the public schema. Only ever allowed on a _test database."""
    check_test_url(url)
    with psycopg.connect(url, autocommit=True) as conn:
        conn.execute("DROP SCHEMA public CASCADE")
        conn.execute("CREATE SCHEMA public")
