"""Who is counted as one visitor behind Cloudflare (D-036, step 3). The real app; every
question here is rejected (422) before a model or a database is needed."""

from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient

from app.api.ask import get_answer_model, get_conn, get_embedder, get_rerank_model
from app.api.visitor import cloudflare_address
from app.config import Settings, get_settings
from app.main import app

PROXY = "10.0.0.1"
LIMIT = Settings.model_fields["ask_per_minute_per_ip"].default


@pytest.fixture
def behind_cloudflare(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    yield from _app(monkeypatch, "true")


@pytest.fixture
def without_cloudflare(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    yield from _app(monkeypatch, "false")


def _app(monkeypatch: pytest.MonkeyPatch, on: str) -> Iterator[None]:
    monkeypatch.setenv("CLOUDFLARE_CLIENT_IP", on)
    get_settings.cache_clear()
    for dependency in (get_conn, get_embedder, get_answer_model, get_rerank_model):
        app.dependency_overrides[dependency] = lambda: None
    app.state.question_limiter = None
    yield
    app.dependency_overrides.clear()
    app.state.question_limiter = None
    get_settings.cache_clear()


def status(headers: list[tuple[str, str]], direct: str = PROXY) -> int:
    http = TestClient(app, client=(direct, 50_000))
    code: int = http.post("/v1/ask", content="{}", headers=headers).status_code
    return code


def cf(*addresses: str) -> list[tuple[str, str]]:
    return [("CF-Connecting-IP", a) for a in addresses]


def test_two_visitors_behind_the_same_proxy_have_their_own_limit(behind_cloudflare: None) -> None:
    first = [status(cf("198.51.100.7")) for _ in range(LIMIT + 1)]
    assert first == [422] * LIMIT + [429]
    assert status(cf("198.51.100.8")) == 422


def test_a_bad_header_falls_back_to_the_direct_address(behind_cloudflare: None) -> None:
    bad = [[], cf("unknown"), cf(""), cf("198.51.100.1, 198.51.100.2"), cf("198.51.100.1", "::1")]
    assert len(bad) == LIMIT
    assert [status(headers) for headers in bad] == [422] * LIMIT
    assert status(cf("not an address")) == 429  # all of them shared the limit of the proxy
    assert status([], direct="10.0.0.2") == 422


def test_x_forwarded_for_changes_nothing(behind_cloudflare: None) -> None:
    for n in range(LIMIT):
        assert status([*cf("198.51.100.7"), ("X-Forwarded-For", f"192.0.2.{n}")]) == 422
    assert status([*cf("198.51.100.7"), ("X-Forwarded-For", "192.0.2.99")]) == 429


def test_off_by_default_the_header_is_ignored(without_cloudflare: None) -> None:
    assert Settings.model_fields["cloudflare_client_ip"].default is False
    assert [status(cf(f"198.51.100.{n}")) for n in range(LIMIT)] == [422] * LIMIT
    assert status(cf("198.51.100.99")) == 429


def test_invented_addresses_still_meet_the_limit_for_everybody(
    behind_cloudflare: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The known gap: a client that can set the header itself is a new visitor every time.
    The total per day stops it."""
    total = Settings.model_fields["ask_per_day_total"].default
    codes = [status(cf(f"203.0.{n // 250}.{n % 250 + 1}")) for n in range(total + 1)]
    assert codes == [422] * total + [429]


def test_reading_the_header() -> None:
    assert cloudflare_address([" 2001:DB8::1 "]) == "2001:db8::1"
    for values in ([], [""], ["1.2.3"], ["1.2.3.4:80"], ["1.2.3.4", "1.2.3.4"]):
        assert cloudflare_address(values) is None
