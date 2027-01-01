"""Copy the reports to a second REAL Postgres database and check them (D-036, step 5)."""

from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path

import psycopg
import pytest
from corpus import chunks_of, embed_all
from db_helpers import ensure_database, reset_schema
from psycopg.conninfo import conninfo_to_dict, make_conninfo

from app.api.documents import REPORTS
from app.config import get_settings
from app.db.deploy import READER, DeployError, run
from app.embedding.base import Embedder
from app.embedding.fake import FakeEmbedder
from app.ingestion.store import NewDocument, save_document

pytestmark = pytest.mark.integration


@dataclass
class Live:
    url: str
    env: Path
    folder: Path
    asked: list[str] = field(default_factory=list)

    def run(self, *argv: str, answer: str = "yes") -> None:
        def confirm(prompt: str) -> str:
            self.asked.append(prompt)
            return answer

        run(list(argv), self.env, self.folder, confirm)

    def execute(self, query: str) -> list[tuple[object, ...]]:
        with psycopg.connect(self.url, autocommit=True) as c:
            cursor = c.execute(query.encode())
            return cursor.fetchall() if cursor.description else []

    def count(self) -> tuple[object, ...]:
        return self.execute("SELECT (SELECT count(*) FROM documents), count(*) FROM chunks")[0]


@pytest.fixture
def live(migrated_db: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Live]:
    with psycopg.connect(migrated_db, autocommit=True) as c:
        for content_hash in REPORTS:
            doc = NewDocument(title="é\ttab\\", content_hash=content_hash, page_count=1)
            texts = [f"{content_hash}\nline two \\N \\. {n}" for n in range(3)]
            save_document(c, doc, {"small": chunks_of(texts), "large": chunks_of(texts[:1])})
        embed_all(c, Embedder(FakeEmbedder()))
        c.execute("UPDATE documents SET status = 'ready'")
    monkeypatch.setenv("DATABASE_URL", migrated_db)
    get_settings.cache_clear()
    parts = conninfo_to_dict(migrated_db)
    url = make_conninfo(migrated_db, dbname="ntsb_rag_deploy_test")
    ensure_database(url)
    reset_schema(url)
    env = tmp_path / "deploy.env"
    env.write_text(
        f"DEPLOY_DATABASE_URL=postgresql://{parts['user']}:[YOUR-PASSWORD]@{parts['host']}:"
        f"{parts.get('port', 5432)}/ntsb_rag_deploy_test\n"
        f"DEPLOY_DATABASE_PASSWORD={parts['password']}\n"
    )
    target = Live(url, env, tmp_path / "dump")
    target.execute("DROP ROLE IF EXISTS anon")
    target.execute("CREATE ROLE anon")  # Supabase has this role
    target.execute("ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT ALL ON TABLES TO anon")
    try:
        yield target
    finally:
        get_settings.cache_clear()
        reset_schema(url)
        for role in ("anon", READER):
            if target.execute(f"SELECT 1 FROM pg_roles WHERE rolname = '{role}'"):
                target.execute(f"DROP OWNED BY {role}")
                target.execute(f"DROP ROLE {role}")


def test_dump_load_and_check(live: Live, capsys: pytest.CaptureFixture[str]) -> None:
    live.run("dump")
    live.run("load")
    assert live.count() == (24, 96)
    assert "24 reports and 96 chunks" in live.asked[0]
    out = capsys.readouterr().out
    assert out.count("OK: ") == 3
    values = dict(line.split("=", 1) for line in live.env.read_text().split())
    assert READER in values["READER_DATABASE_URL"]
    password = str(conninfo_to_dict(values["READER_DATABASE_URL"])["password"])
    assert len(password) > 30 and password not in out and "postgresql://" not in out
    live.run("check")
    # Supabase's web roles get nothing, although they were given everything by default.
    privileges = live.execute(
        "SELECT 1 FROM information_schema.table_privileges WHERE grantee = 'anon'"
    )
    assert privileges == []


def test_a_second_load_needs_replace_and_keeps_the_app_s_password(live: Live) -> None:
    live.run("dump")
    live.run("load")
    before = live.env.read_text()
    live.execute("DELETE FROM documents WHERE content_hash = '" + min(REPORTS) + "'")
    with pytest.raises(DeployError, match="already has reports"):
        live.run("load")
    assert live.count() == (23, 92)
    with pytest.raises(DeployError, match="Nothing was changed"):
        live.run("load", "--replace", answer="y")
    assert live.count() == (23, 92)
    live.run("load", "--replace")
    assert live.count() == (24, 96) and live.env.read_text() == before


def test_a_failed_load_changes_nothing(live: Live) -> None:
    live.run("dump")
    live.run("load")
    # Something in the database that refuses the last of the new rows.
    live.execute("ALTER TABLE chunks ADD CONSTRAINT no CHECK (chunk_index < 2) NOT VALID")
    with pytest.raises(psycopg.errors.CheckViolation):
        live.run("load", "--replace")
    assert live.count() == (24, 96)


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ("UPDATE chunks SET text = text || '!' WHERE chunk_index = 2", "chunks is not the same"),
        ("UPDATE documents SET title = 'x'", "documents is not the same"),
        (f"GRANT DELETE ON chunks TO {READER}", "can do more than read"),
        (f"GRANT SELECT ON schema_migrations TO {READER}", "can do more than read"),
    ],
)
def test_check_finds_a_difference(live: Live, change: str, message: str) -> None:
    live.run("dump")
    live.run("load")
    live.execute(change)
    with pytest.raises(DeployError, match=message):
        live.run("check")


def test_a_changed_dump_and_an_incomplete_source_are_refused(live: Live) -> None:
    live.run("dump")
    file = live.folder / "chunks.copy"
    file.write_bytes(file.read_bytes()[:-1])
    with pytest.raises(DeployError, match="changed or is not complete"):
        live.run("load")
    assert live.asked == []
    with psycopg.connect(get_settings().database_url, autocommit=True) as c:
        c.execute("DELETE FROM documents WHERE content_hash = %s", (min(REPORTS),))
    with pytest.raises(DeployError, match="exactly the 24 complete reports"):
        live.run("dump")
