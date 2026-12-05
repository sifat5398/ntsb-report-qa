"""Apply numbered SQL migrations (backend/migrations/NNN_name.sql) in order.

Rules (DECISIONS.md D-019):
- Each file runs once, inside its own transaction, and is recorded in
  `schema_migrations` with its sha256 checksum.
- An applied file must never change. If its checksum differs, we stop with an
  error: write a new numbered file instead.
- A session advisory lock stops two runners from migrating at the same time.
  On Supabase, run migrations over the DIRECT connection, not the transaction
  pooler: session advisory locks do not work through the pooler.

Usage:  cd backend && uv run python -m app.db.migrate   (or: make migrate)
"""

from __future__ import annotations

import hashlib
import re
import sys
from dataclasses import dataclass
from pathlib import Path

import psycopg

MIGRATIONS_DIR = Path(__file__).resolve().parents[2] / "migrations"
FILENAME = re.compile(r"^(\d{3})_[a-z0-9_]+\.sql$")
LOCK_KEY = 7_514_200_301  # any fixed number; identifies "the migration lock"


class MigrationError(Exception):
    pass


@dataclass(frozen=True, slots=True)
class Migration:
    version: int
    path: Path
    sha256: str


def load_migrations(directory: Path = MIGRATIONS_DIR) -> list[Migration]:
    migrations: list[Migration] = []
    for path in sorted(directory.glob("*.sql")):
        match = FILENAME.match(path.name)
        if match is None:
            raise MigrationError(f"Bad migration file name: {path.name} (expected NNN_name.sql)")
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        migrations.append(Migration(int(match.group(1)), path, digest))
    versions = [m.version for m in migrations]
    if len(set(versions)) != len(versions):
        raise MigrationError(f"Duplicate migration numbers in {directory}")
    return migrations


def apply_migrations(conninfo: str, directory: Path = MIGRATIONS_DIR) -> list[str]:
    """Apply pending migrations. Returns the file names that were applied."""
    migrations = load_migrations(directory)
    applied_now: list[str] = []
    with psycopg.connect(conninfo, autocommit=True) as conn:
        conn.execute("SELECT pg_advisory_lock(%s)", (LOCK_KEY,))
        try:
            conn.execute(
                "CREATE TABLE IF NOT EXISTS schema_migrations ("
                " version int PRIMARY KEY, filename text NOT NULL,"
                " sha256 text NOT NULL, applied_at timestamptz NOT NULL DEFAULT now())"
            )
            rows = conn.execute("SELECT version, filename, sha256 FROM schema_migrations")
            applied = {version: (name, digest) for version, name, digest in rows.fetchall()}
            on_disk = {m.version for m in migrations}
            for version, (name, _) in applied.items():
                if version not in on_disk:
                    raise MigrationError(f"Applied migration {name} is missing from {directory}")
            for m in migrations:
                if m.version in applied:
                    if applied[m.version][1] != m.sha256:
                        raise MigrationError(
                            f"{m.path.name} was changed after it was applied. "
                            "Do not edit applied migrations; add a new numbered file."
                        )
                    continue
                with conn.transaction():
                    conn.execute(m.path.read_bytes())
                    conn.execute(
                        "INSERT INTO schema_migrations (version, filename, sha256)"
                        " VALUES (%s, %s, %s)",
                        (m.version, m.path.name, m.sha256),
                    )
                applied_now.append(m.path.name)
        finally:
            conn.execute("SELECT pg_advisory_unlock(%s)", (LOCK_KEY,))
    return applied_now


def main() -> None:
    from app.config import get_settings

    applied = apply_migrations(get_settings().database_url)
    print(f"Applied {len(applied)} migration(s): {', '.join(applied) or 'none (up to date)'}")


if __name__ == "__main__":
    try:
        main()
    except MigrationError as exc:
        print(f"Migration error: {exc}", file=sys.stderr)
        sys.exit(1)
