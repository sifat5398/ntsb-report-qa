"""Migrations run against a REAL Postgres test database."""

import shutil
from pathlib import Path

import psycopg
import pytest

from app.db.migrate import MIGRATIONS_DIR, MigrationError, apply_migrations, load_migrations

pytestmark = pytest.mark.integration


def _scalar(url: str, query: str) -> object:
    with psycopg.connect(url) as conn:
        row = conn.execute(query.encode()).fetchone()
    assert row is not None
    return row[0]


def test_files_are_numbered_without_gaps() -> None:
    versions = [m.version for m in load_migrations()]
    assert versions == list(range(1, len(versions) + 1))


def test_apply_to_empty_db_then_rerun_changes_nothing(fresh_db: str) -> None:
    first = apply_migrations(fresh_db)
    second = apply_migrations(fresh_db)
    print(f"\nfirst run applied: {first}\nsecond run applied: {second}")
    assert first == [m.path.name for m in load_migrations()]
    assert first[:3] == [
        "001_extensions.sql",
        "002_documents_and_chunks.sql",
        "003_hnsw_per_config.sql",
    ]
    assert second == []
    assert _scalar(fresh_db, "SELECT count(*) FROM schema_migrations") == len(first)


def test_expected_indexes_exist(migrated_db: str) -> None:
    with psycopg.connect(migrated_db) as conn:
        rows = conn.execute(
            "SELECT indexname, indexdef FROM pg_indexes WHERE tablename = 'chunks'"
        ).fetchall()
    defs: dict[str, str] = dict(rows)
    print("\n" + "\n".join(f"{k}: {v}" for k, v in sorted(defs.items())))
    # 003 replaced the global HNSW index with one partial index per preset (D-022).
    assert "chunks_embedding_hnsw" not in defs
    for config in ("small", "large"):
        definition = defs[f"chunks_embedding_hnsw_{config}"]
        assert "USING hnsw (embedding vector_cosine_ops)" in definition
        assert f"WHERE (chunk_config = '{config}'::text)" in definition
    assert "USING gin (tsv)" in defs["chunks_tsv_gin"]
    assert "WHERE (embedding IS NULL)" in defs["chunks_not_embedded"]


def test_edited_applied_migration_is_refused(fresh_db: str, tmp_path: Path) -> None:
    for path in MIGRATIONS_DIR.glob("*.sql"):
        shutil.copy(path, tmp_path / path.name)
    apply_migrations(fresh_db, tmp_path)
    edited = tmp_path / "002_documents_and_chunks.sql"
    edited.write_text(edited.read_text() + "\n-- a harmless-looking edit\n")
    with pytest.raises(MigrationError, match="was changed after it was applied") as exc:
        apply_migrations(fresh_db, tmp_path)
    print(f"\nrefused: {exc.value}")


def test_failed_migration_rolls_back_and_is_not_recorded(fresh_db: str, tmp_path: Path) -> None:
    for path in MIGRATIONS_DIR.glob("*.sql"):
        shutil.copy(path, tmp_path / path.name)
    applied = len(load_migrations())
    (tmp_path / f"{applied + 1:03d}_broken.sql").write_text(
        "CREATE TABLE half_done (id int);\nSELECT this_is_not_valid_sql;\n"
    )
    with pytest.raises(psycopg.Error):
        apply_migrations(fresh_db, tmp_path)
    assert _scalar(fresh_db, "SELECT count(*) FROM schema_migrations") == applied
    assert _scalar(fresh_db, "SELECT to_regclass('half_done') IS NULL") is True


def test_bad_file_name_is_refused(tmp_path: Path) -> None:
    (tmp_path / "3_no_padding.sql").write_text("SELECT 1;")
    with pytest.raises(MigrationError, match="Bad migration file name"):
        load_migrations(tmp_path)


def test_embedding_columns_are_all_set_or_all_null(migrated_db: str) -> None:
    with psycopg.connect(migrated_db) as conn:
        doc = conn.execute(
            "INSERT INTO documents (title, content_hash, page_count)"
            " VALUES ('t', 'h', 1) RETURNING id"
        ).fetchone()
        assert doc is not None
        with pytest.raises(psycopg.errors.CheckViolation):
            conn.execute(
                "INSERT INTO chunks (document_id, chunk_config, chunk_index, context, text,"
                " page_start, page_end, spans, embedding_model)"
                " VALUES (%s, 'small', 0, 'c', 'x', 1, 1, '[]', 'only-the-model')",
                (doc[0],),
            )
