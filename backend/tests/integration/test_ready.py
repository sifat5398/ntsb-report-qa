"""GET /readyz on a REAL Postgres (D-036, step 3)."""

from collections.abc import Callable, Iterator

import psycopg
import pytest
from corpus import chunks_of, embed_all
from fastapi.testclient import TestClient

from app.api.documents import REPORTS
from app.config import get_settings
from app.embedding.base import Embedder
from app.embedding.fake import FakeEmbedder
from app.ingestion.store import NewDocument, save_document
from app.main import app

pytestmark = pytest.mark.integration


@pytest.fixture
def ready(
    migrated_db: str, monkeypatch: pytest.MonkeyPatch
) -> Iterator[Callable[[], tuple[int, str]]]:
    with psycopg.connect(migrated_db, autocommit=True) as c:
        for content_hash in REPORTS:
            doc = NewDocument(title="x", content_hash=content_hash, page_count=1)
            save_document(c, doc, {"small": chunks_of([f"Text of {content_hash}."])})
        embed_all(c, Embedder(FakeEmbedder()))
        c.execute("UPDATE documents SET status = 'ready'")
    monkeypatch.setenv("DATABASE_URL", migrated_db)
    get_settings.cache_clear()

    def call() -> tuple[int, str]:
        r = TestClient(app).get("/readyz")
        return r.status_code, r.text

    yield call
    get_settings.cache_clear()


def test_ready_with_24_complete_reports(ready: Callable[[], tuple[int, str]]) -> None:
    assert ready() == (200, '{"status":"ok","reports":24}')


@pytest.mark.parametrize(
    "broken",
    [
        "UPDATE documents SET status = 'processing' WHERE content_hash = %s",
        "DELETE FROM documents WHERE content_hash = %s",
        "DELETE FROM chunks USING documents d WHERE document_id = d.id AND content_hash = %s",
        "UPDATE chunks SET embedding = NULL, embedding_model = NULL, embed_hash = NULL,"
        " embedded_at = NULL FROM documents d WHERE document_id = d.id AND content_hash = %s",
    ],
)
def test_one_missing_report_is_found(
    ready: Callable[[], tuple[int, str]], migrated_db: str, broken: str
) -> None:
    with psycopg.connect(migrated_db, autocommit=True) as c:
        c.execute(broken.encode(), (min(REPORTS),))
    status, text = ready()
    assert status == 503 and "23 of 24 reports" in text


def test_no_database_is_a_503_without_details(
    ready: Callable[[], tuple[int, str]], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("DATABASE_URL", "postgresql://someuser:somepass@localhost:1/x")
    get_settings.cache_clear()
    status, text = ready()
    assert status == 503 and "does not answer" in text
    for detail in ("someuser", "somepass", "localhost"):
        assert detail not in text
    assert TestClient(app).get("/healthz").status_code == 200  # this one needs no database
