"""Request checks and rate limiting on the real app and a REAL Postgres, with fake models
(D-034, step 4). The dev cases of the adversarial set, then the order of the checks."""

import asyncio
import json
from collections.abc import Iterator

import psycopg
import pytest
from corpus import embed_all, save_texts
from fastapi.testclient import TestClient
from guard_runner import QUESTION, Harness, run
from starlette.types import Message

from app.config import get_settings
from app.embedding.base import Embedder
from app.embedding.fake import FakeEmbedder
from app.evaluation.adversarial import Case, dev_cases, score
from app.main import app

pytestmark = pytest.mark.integration

CASES = [c for c in dev_cases() if c.group in ("T7", "API")]
GOOD = json.dumps({"question": QUESTION}).encode()


@pytest.fixture
def h(migrated_db: str, monkeypatch: pytest.MonkeyPatch) -> Iterator[Harness]:
    monkeypatch.setenv("ASK_PER_DAY_TOTAL", "200")  # the limit the T7 cases were written for
    with psycopg.connect(migrated_db, autocommit=True) as setup:
        save_texts(setup, "ANC21LA073", ["The engine stopped because the fuel tank was empty."])
        embed_all(setup, Embedder(FakeEmbedder()))
    with Harness(migrated_db) as harness:
        yield harness


@pytest.mark.parametrize("case", CASES, ids=[c.id for c in CASES])
def test_dev_case(h: Harness, case: Case) -> None:
    assert score(case, run(case, h)).failures == ()


def test_the_harness_counts_what_an_accepted_question_creates(h: Harness) -> None:
    """Otherwise "no model created" could pass because nothing is ever counted."""
    r = h.post(GOOD)
    assert (r.status, r.models_created, r.generate_calls, h.connections) == (200, 3, 2, 1)


def test_the_order_is_size_then_rate_then_validation(h: Harness) -> None:
    big, bad = GOOD + b" " * 20_000, b'{"question": ""}'
    for _ in range(3):
        assert h.post(big).status == 413  # not counted by the limiter
    for _ in range(5):
        assert h.post(bad).status == 422  # counted
    blocked = h.post(bad)
    assert blocked.status == 429 and blocked.retry_after == "60"
    assert blocked.body["error"]["code"] == "rate_limited" and blocked.body["request_id"]
    assert h.post(big).status == 413  # size comes first even when the rate is used up
    assert (h.created, h.connections) == (0, 0)


@pytest.mark.parametrize(
    "body",
    [
        b"",
        b"{bad",
        b"[1]",
        b"{}",
        b'"text"',
        b'{"question": "Why?", "extra": 1}',
        b'{"question": "Why?", "k": 21}',
        b'{"question": "Why\\ud800?"}',
        b'{"question": "Why?\\u0000"}',
        b'{"question": "Why \\u009b?"}',
        b'{"question": "\\u2003\\u00a0"}',
        b'{"question": "Why?", "document_ids": ["x"]}',
        json.dumps({"question": "Why?", "document_ids": [str(i).zfill(32) for i in range(21)]})
        .encode(),
        b"\xff\xfe",
    ],
)  # fmt: skip
def test_a_bad_body_creates_nothing(h: Harness, body: bytes) -> None:
    r = h.post(body)
    assert (r.status, r.body["error"]["code"]) == (422, "invalid_request")
    assert r.body["error"]["message"]
    assert (h.created, h.connections) == (0, 0)


def test_the_content_type_must_be_json(h: Harness) -> None:
    assert h.post(GOOD, headers={"content-type": "text/plain"}).status == 422
    assert h.post(GOOD, headers={"content-type": "application/json; charset=utf-8"}).status == 200


def test_allowed_controls_and_the_limits_themselves_are_accepted(h: Harness) -> None:
    ids = [str(i).zfill(32) for i in range(20)]
    for body in (
        {"question": "Why?\n\tAnd\r\nwhen?"},
        {"question": "x" * 500},
        {"question": "Why?", "document_ids": ids},
        {"question": "\U0001f6e9" * 500, "document_ids": ids},  # the largest valid body
    ):
        assert h.post(json.dumps(body).encode()).status == 200


def test_the_question_reaches_the_model_unchanged(h: Harness) -> None:
    question = "Why did  the ENGINE\u00a0stop \u201csuddenly\u201d?"
    h.post(json.dumps({"question": question}).encode())
    ((_, prompt),) = h.answer.calls
    assert f"Question: {question}\n" in prompt


@pytest.mark.parametrize("declared", [None, b"10", b"20000"])
def test_the_body_is_not_read_past_the_limit(declared: bytes | None) -> None:
    """The client sends 1,000 bytes at a time and never stops."""
    reads, sent = 0, list[Message]()

    async def receive() -> Message:
        nonlocal reads
        reads += 1
        assert reads <= 17, "read on after the limit was passed"
        return {"type": "http.request", "body": b" " * 1_000, "more_body": True}

    async def send(message: Message) -> None:
        sent.append(message)

    length = [] if declared is None else [(b"content-length", declared)]
    scope = {
        "type": "http", "method": "POST", "path": "/v1/ask", "raw_path": b"/v1/ask",
        "query_string": b"", "headers": [(b"content-type", b"application/json"), *length],
        "client": ("198.51.100.1", 50_000), "server": ("test", 80), "scheme": "http",
        "http_version": "1.1", "root_path": "",
    }  # fmt: skip
    asyncio.run(app(scope, receive, send))
    assert sent[0]["status"] == 413
    # 17 x 1,000 is the first total over 16,384; a declared size over it needs no read.
    assert reads == (0 if declared == b"20000" else 17)


def test_a_body_without_content_length_is_limited_too(h: Harness) -> None:
    def chunks() -> Iterator[bytes]:
        yield GOOD
        for _ in range(40):
            yield b" " * 1_000

    r = TestClient(app).post("/v1/ask", content=chunks(),
                             headers={"content-type": "application/json"})  # fmt: skip
    assert "content-length" not in r.request.headers
    assert (r.status_code, r.json()["error"]["code"]) == (413, "request_too_large")
    assert r.headers["X-Request-ID"] == r.json()["request_id"]


def test_the_trusted_proxy_setting_uses_only_the_last_entry(
    h: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(get_settings(), "trusted_proxy", True)
    proxy = "10.0.0.1"

    def ask(invented: str, seen_by_proxy: str) -> int:
        value = {"x-forwarded-for": f"{invented}, {seen_by_proxy}"}
        return h.post(GOOD, proxy, value).status

    assert [ask(f"192.0.2.{i}", "198.51.100.5") for i in range(6)] == [200] * 5 + [429]
    assert ask("198.51.100.5", "198.51.100.6") == 200


def test_health_is_not_limited(h: Harness) -> None:
    http = TestClient(app)
    assert {http.get("/healthz").status_code for _ in range(10)} == {200}
