"""CORS on the real app (D-035). No database and no model: the dependencies are empty,
and every POST here is rejected before a question is answered."""

from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient
from httpx import Response
from pydantic import ValidationError

from app.api.ask import get_answer_model, get_conn, get_embedder, get_rerank_model
from app.config import Settings
from app.main import app

ALLOWED = Settings().cors_allowed_origins[0]
OTHER = "https://evil.example"
ALLOW_ORIGIN = "access-control-allow-origin"


@pytest.fixture
def http() -> Iterator[TestClient]:
    for dependency in (get_conn, get_embedder, get_answer_model, get_rerank_model):
        app.dependency_overrides[dependency] = lambda: None
    app.state.question_limiter = None  # a fresh rate limit
    try:
        yield TestClient(app)
    finally:
        app.dependency_overrides.clear()
        app.state.question_limiter = None


def readable(response: Response, header: str) -> bool:
    """The browser's rule: a page on ALLOWED may read this header of this response."""
    exposed = response.headers.get("access-control-expose-headers", "").lower().split(", ")
    return response.headers.get(ALLOW_ORIGIN) == ALLOWED and header.lower() in exposed


def ask(http: TestClient, origin: str = ALLOWED, content: str = "{}") -> Response:
    headers = {"Origin": origin, "Content-Type": "application/json"}
    response: Response = http.post("/v1/ask", content=content, headers=headers)
    return response


def preflight(http: TestClient, origin: str, method: str) -> Response:
    response: Response = http.options(
        "/v1/ask",
        headers={
            "Origin": origin,
            "Access-Control-Request-Method": method,
            "Access-Control-Request-Headers": "content-type",
        },
    )
    return response


def test_allowed_origin_without_cookies(http: TestClient) -> None:
    r = http.get("/healthz", headers={"Origin": ALLOWED})
    assert r.headers[ALLOW_ORIGIN] == ALLOWED
    assert "access-control-allow-credentials" not in r.headers


def test_other_origin_gets_no_permission(http: TestClient) -> None:
    assert ALLOW_ORIGIN not in http.get("/healthz", headers={"Origin": OTHER}).headers
    assert ALLOW_ORIGIN not in ask(http, OTHER).headers


def test_preflight(http: TestClient) -> None:
    good = preflight(http, ALLOWED, "POST")
    assert good.status_code == 200 and good.headers[ALLOW_ORIGIN] == ALLOWED
    assert good.headers["access-control-allow-methods"] == "GET, POST"
    assert preflight(http, ALLOWED, "DELETE").status_code == 400
    other = preflight(http, OTHER, "POST")
    assert other.status_code == 400 and ALLOW_ORIGIN not in other.headers


def test_413_and_422_are_readable(http: TestClient) -> None:
    too_large = ask(http, content="x" * (Settings().ask_max_body_bytes + 1))
    assert too_large.status_code == 413 and readable(too_large, "X-Request-ID")
    invalid = ask(http)
    assert invalid.status_code == 422 and readable(invalid, "X-Request-ID")


def test_retry_after_is_readable_on_a_429(http: TestClient) -> None:
    replies = [ask(http) for _ in range(Settings().ask_per_minute_per_ip + 1)]
    assert [r.status_code for r in replies[:-1]] == [422] * (len(replies) - 1)
    last = replies[-1]
    assert last.status_code == 429
    assert int(last.headers["Retry-After"]) >= 1
    assert readable(last, "Retry-After")


def test_origins_from_the_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CORS_ALLOWED_ORIGINS", "https://a.example, http://localhost:3001")
    assert Settings().cors_allowed_origins == ("https://a.example", "http://localhost:3001")


@pytest.mark.parametrize(
    "bad",
    ["*", "https://*.example.com", "null", "http://a.example", "https://a.example/", "a.example"],
)
def test_bad_origin_stops_the_app(monkeypatch: pytest.MonkeyPatch, bad: str) -> None:
    monkeypatch.setenv("CORS_ALLOWED_ORIGINS", bad)
    with pytest.raises(ValidationError):
        Settings()
