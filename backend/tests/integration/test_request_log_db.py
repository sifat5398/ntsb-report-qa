"""The log line of answered, refused and failed questions, on the real app and a REAL
Postgres (D-036, step 2). The Gemini clients are the real ones with a fake network."""

import json
import logging
from collections.abc import Iterator
from typing import Any

import httpx
import psycopg
import pytest
from corpus import embed_all, save_texts
from fastapi import Request
from fastapi.testclient import TestClient
from gen_fixtures import reply

from app.api import logs
from app.api.ask import get_answer_model, get_conn, get_embedder, get_rerank_model
from app.embedding.base import Embedder
from app.embedding.budget import DailyBudget
from app.embedding.fake import FakeEmbedder
from app.embedding.gemini import GeminiEmbedder
from app.generation.gemini import GeminiAnswerModel
from app.ingestion.store import Conn
from app.main import app

pytestmark = pytest.mark.integration

QUOTE = "the airplane accumulated ice during the descent"
QUESTION = "What did the zebrafinch pilot report?"
Replies = dict[str, list[httpx.Response]]


def gemini(text: str) -> httpx.Response:
    return httpx.Response(200, json={"candidates": [{"content": {"parts": [{"text": text}]}}]})


def client(replies: list[httpx.Response]) -> httpx.Client:
    return httpx.Client(transport=httpx.MockTransport(lambda request: replies.pop(0)))


@pytest.fixture
def ask(migrated_db: str, capsys: pytest.CaptureFixture[str]) -> Iterator[Any]:
    with psycopg.connect(migrated_db, autocommit=True) as setup:
        save_texts(setup, "ANC21LA073", [f"The pilot said that {QUOTE}."])
        embed_all(setup, Embedder(FakeEmbedder()))
    replies: Replies = {"rerank": [], "answer": [], "embed": []}

    def conn() -> Iterator[Conn]:
        with psycopg.connect(migrated_db, autocommit=True) as c:
            yield c

    def model(kind: str, attempts: int) -> Any:
        def make(request: Request) -> GeminiAnswerModel:
            raw = GeminiAnswerModel(
                "k" * 20, model="m", budget=DailyBudget(None), max_requests_per_run=3,
                max_attempts=attempts, client=client(replies[kind]), sleep=lambda s: None,
            )  # fmt: skip
            logs.track(request, raw)
            return raw

        return make

    def embedder(request: Request) -> Embedder:
        if not replies["embed"]:
            return Embedder(FakeEmbedder())
        raw = GeminiEmbedder("k" * 20, budget=DailyBudget(None), client=client(replies["embed"]))
        logs.track(request, raw)
        return Embedder(raw)

    app.dependency_overrides |= {
        get_conn: conn,
        get_embedder: embedder,
        get_rerank_model: model("rerank", 1),
        get_answer_model: model("answer", 3),
    }
    app.state.question_limiter = None
    saved = {name: _state(name) for name in LOGGERS}

    def run(**given: list[httpx.Response]) -> tuple[httpx.Response, dict[str, Any], str]:
        replies.update(given)
        with TestClient(app, raise_server_exceptions=False) as http:  # starts the real set-up
            response = http.post("/v1/ask", json={"question": QUESTION})
        printed = capsys.readouterr().out
        (line,) = [x for x in printed.splitlines() if '"event": "question"' in x]
        return response, json.loads(line), printed

    try:
        yield run
    finally:
        app.dependency_overrides.clear()
        app.state.question_limiter = None
        for name, (handlers, level, propagate, disabled) in saved.items():
            logger = logging.getLogger(name)
            logger.handlers, logger.propagate, logger.disabled = handlers, propagate, disabled
            logger.setLevel(level)


LOGGERS = ("", "ntsb", logs.QUESTIONS, "uvicorn", "uvicorn.error", "uvicorn.access")


def _state(name: str) -> tuple[list[logging.Handler], int, bool, bool]:
    logger = logging.getLogger(name)
    return list(logger.handlers), logger.level, logger.propagate, logger.disabled


GOOD = reply(("Ice built up.", [("S1", QUOTE)]))
OVERLOADED = {"error": {"message": f"overloaded while reading: {QUESTION}"}}


def test_answered(ask: Any) -> None:
    response, line, printed = ask(rerank=[gemini('{"ranking": ["C1"]}')], answer=[gemini(GOOD)])
    assert response.json()["refused"] is False
    assert (line["status"], line["outcome"], line["refusal_reason"]) == (200, "answered", None)
    assert line["request_id"] == response.headers["X-Request-ID"]
    assert {"retrieve", "rerank", "total"} <= set(line["ms_parts"]) and line["ms"] >= 0
    assert (line["rerank_fallback"], line["gemini_failed"], line["gemini_503"]) == (None, [], 0)
    for hidden in ("zebrafinch", "Ice built up", "accumulated"):  # no question, no answer
        assert hidden not in printed


def test_refused_after_a_rerank_fallback_and_a_retry(ask: Any) -> None:
    down = [httpx.Response(503, json=OVERLOADED) for _ in range(2)]
    refusal = gemini(json.dumps({"answerable": False, "claims": []}))
    _, line, printed = ask(rerank=down[:1], answer=[down[1], refusal])
    assert (line["outcome"], line["refusal_reason"]) == ("refused", "model_refused")
    assert line["rerank_fallback"] == "unavailable"
    assert (line["gemini_failed"], line["gemini_503"]) == ([503, 503], 2)
    assert "overloaded while reading: [question]" in printed and "zebrafinch" not in printed


def test_model_down(ask: Any) -> None:
    down = [httpx.Response(503, json=OVERLOADED) for _ in range(4)]
    response, line, printed = ask(rerank=down[:1], answer=down[1:])
    assert response.status_code == 503
    assert (line["status"], line["outcome"], line["gemini_503"]) == (503, "unavailable", 4)
    assert "zebrafinch" not in printed


def test_prepaid_credit_used_up(ask: Any) -> None:
    """Google answers 402 when the credit is used up (D-036). The first call is the one of the
    embedder, so the visitor sees "Not available right now", not an error of the page."""
    paid = {"error": {"message": "Payment required"}}
    response, line, _ = ask(embed=[httpx.Response(402, json=paid)])
    assert response.status_code == 503 and response.json()["error"]["code"] == "unavailable"
    assert (line["outcome"], line["gemini_failed"]) == ("unavailable", [402])
