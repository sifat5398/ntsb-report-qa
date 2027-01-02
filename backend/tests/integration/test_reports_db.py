"""A fresh clone fills its empty REAL Postgres database from the file (D-037)."""

from pathlib import Path

import pytest
import test_deploy_db
from test_deploy_db import Live

from app.db import reports
from app.db.deploy import DeployError

pytestmark = pytest.mark.integration
live = test_deploy_db.live  # the 24 reports, and a second database


@pytest.fixture
def file(live: Live, tmp_path: Path) -> bytes:
    live.run("dump")
    return reports.pack(live.folder, tmp_path / "dataset.json").read_bytes()


def test_load_into_an_empty_database_and_again(live: Live, file: bytes) -> None:
    assert "24 reports" in reports.load(live.url, file)
    before = live.count()
    assert before[0] == 24
    assert "already there" in reports.load(live.url, file)
    assert live.count() == before


def test_other_reports_are_never_changed(live: Live, file: bytes) -> None:
    reports.load(live.url, file)
    live.execute("DELETE FROM documents WHERE id = (SELECT min(id::text)::uuid FROM documents)")
    with pytest.raises(DeployError, match="Nothing was changed"):
        reports.load(live.url, file)
    assert live.count()[0] == 23


def test_a_failed_load_leaves_the_database_empty(
    live: Live,
    file: bytes,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(reports, "different_table", lambda *_: "chunks")
    with pytest.raises(DeployError, match="not the same"):
        reports.load(live.url, file)
    assert live.count() == (0, 0)
