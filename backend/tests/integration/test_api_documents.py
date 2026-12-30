"""GET /v1/documents on a REAL Postgres (D-035)."""

from collections.abc import Iterator
from urllib.parse import urlsplit

import psycopg
import pytest
from corpus import chunks_of
from fastapi.testclient import TestClient

from app.api.ask import get_conn
from app.api.documents import REPORTS
from app.ingestion.store import Conn, NewDocument, save_document
from app.main import app

pytestmark = pytest.mark.integration

EVIL = "https://evil.example/report.pdf"


@pytest.fixture
def http(migrated_db: str) -> Iterator[TestClient]:
    """The 24 reports with a wrong title and link in the database, and one other file."""
    with psycopg.connect(migrated_db, autocommit=True) as setup:
        for content_hash in [*REPORTS, "hash-of-an-uploaded-file"]:
            doc = NewDocument(
                title="Title from the database",
                content_hash=content_hash,
                page_count=1,
                source_url=EVIL,
            )
            save_document(setup, doc, {"small": chunks_of(["Some text."])})
        setup.execute("UPDATE documents SET status = 'ready'")

    def conn() -> Iterator[Conn]:
        with psycopg.connect(migrated_db, autocommit=True) as c:
            yield c

    app.dependency_overrides[get_conn] = conn
    try:
        yield TestClient(app)
    finally:
        app.dependency_overrides.clear()


def test_lists_the_24_reports_with_links_from_the_fixed_list(http: TestClient) -> None:
    r = http.get("/v1/documents")
    assert r.status_code == 200
    docs = r.json()["documents"]
    assert len(docs) == 24 and len({d["id"] for d in docs}) == 24
    fixed = sorted((e.accident_number, e.title, e.source_url) for e in REPORTS.values())
    assert [(d["accident_number"], d["title"], d["ntsb_url"]) for d in docs] == fixed
    assert {urlsplit(d["ntsb_url"]).netloc for d in docs} == {"data.ntsb.gov"}


def test_request_input_changes_nothing(http: TestClient) -> None:
    plain = http.get("/v1/documents").json()
    assert http.get("/v1/documents", params={"ntsb_url": EVIL, "title": "x"}).json() == plain


def test_only_ready_reports_are_listed(http: TestClient, migrated_db: str) -> None:
    with psycopg.connect(migrated_db, autocommit=True) as c:
        c.execute(
            "UPDATE documents SET status = 'processing' WHERE content_hash = %s", (min(REPORTS),)
        )
    assert len(http.get("/v1/documents").json()["documents"]) == 23
