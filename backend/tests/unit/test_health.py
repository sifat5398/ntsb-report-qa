import pytest
from fastapi.testclient import TestClient

from app import __version__
from app.config import Settings
from app.main import app

client = TestClient(app)


def test_healthz_returns_ok_and_version() -> None:
    response = client.get("/healthz")
    assert response.status_code == 200
    assert response.json() == {"status": "ok", "version": __version__}


def test_unknown_route_returns_404() -> None:
    assert client.get("/does-not-exist").status_code == 404


def test_settings_read_database_url_from_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DATABASE_URL", "postgresql://u:p@example:5432/db")
    assert Settings().database_url == "postgresql://u:p@example:5432/db"
