"""POST /v1/ask on a REAL Postgres, with FakeEmbedder and a fake answer model
(dependency overrides; no network). Checks the HTTP contract of D-029."""

from collections.abc import Iterator

import psycopg
import pytest
from corpus import embed_all, save_texts
from fastapi.testclient import TestClient
from gen_fixtures import label_of, reply

from app.api.ask import get_answer_model, get_conn, get_embedder, get_rerank_model
from app.embedding.base import Embedder
from app.embedding.fake import FakeEmbedder
from app.generation.model import FakeAnswerModel, ModelError, ModelUnavailable, Script
from app.ingestion.store import Conn
from app.main import app

pytestmark = pytest.mark.integration

QUOTE = "the airplane accumulated ice during the descent"
TEXTS = [f"Paragraph {i}: the flight continued in clear weather." for i in range(8)]
TEXTS.append("The pilot of N97HA reported that\nthe airplane accumulated ice during the descent.")
LONG_SENTENCES = [
    f"Sentence {i} says the left engine of the twin airplane lost power over the ridge line."
    for i in range(1, 6)
]
TEXTS.append("\n".join(LONG_SENTENCES))
LONG_QUOTE = " ".join(LONG_SENTENCES)  # 445 characters, exact


# The reranker the API gets: by default it picks nothing, so the vector order stays.
RERANKER: dict[str, FakeAnswerModel] = {}


@pytest.fixture
def client(migrated_db: str) -> Iterator[tuple[TestClient, list[FakeAnswerModel]]]:
    with psycopg.connect(migrated_db, autocommit=True) as setup:
        save_texts(setup, "ANC21LA073", TEXTS)
        embed_all(setup, Embedder(FakeEmbedder()))
    models: list[FakeAnswerModel] = []

    def conn() -> Iterator[Conn]:
        with psycopg.connect(migrated_db, autocommit=True) as c:
            yield c

    app.dependency_overrides[get_conn] = conn
    app.dependency_overrides[get_embedder] = lambda: Embedder(FakeEmbedder())
    app.dependency_overrides[get_answer_model] = lambda: models[-1]
    RERANKER["model"] = FakeAnswerModel('{"ranking": []}')
    app.dependency_overrides[get_rerank_model] = lambda: RERANKER["model"]
    app.state.question_limiter = None  # a fresh rate limit for every test
    try:
        yield TestClient(app, raise_server_exceptions=False), models
    finally:
        app.dependency_overrides.clear()


def use(models: list[FakeAnswerModel], script: Script) -> FakeAnswerModel:
    models.append(FakeAnswerModel(script))
    return models[-1]


def good(system: str, prompt: str) -> str:
    return reply(("Ice built up on the airplane.", [(label_of(prompt, QUOTE), QUOTE)]))


def test_answered(client: tuple[TestClient, list[FakeAnswerModel]]) -> None:
    http, models = client
    use(models, good)
    r = http.post("/v1/ask", json={"question": "N97HA ice descent"})
    assert r.status_code == 200
    body = r.json()
    assert body["refused"] is False and body["refusal_reason"] is None
    assert body["answer"] == "Ice built up on the airplane. [1]"
    (c,) = body["citations"]
    assert (c["n"], c["title"], c["page"], c["quote"]) == (1, "ANC21LA073", 1, QUOTE)
    assert body["claims"] == [{"text": "Ice built up on the airplane.", "citations": [1]}]
    assert body["retrieval"]["strategy"] == "vector" and body["retrieval"]["collapse"] is True
    assert body["retrieval"]["top_similarity"] is not None
    assert body["usage"]["model"] == "fake-answer-model"
    assert r.headers["X-Request-ID"] == body["request_id"]


def test_a_long_exact_quote_is_truncated_and_marked(
    client: tuple[TestClient, list[FakeAnswerModel]],
) -> None:
    http, models = client

    def long(system: str, prompt: str) -> str:
        return reply(
            ("The left engine lost power.", [(label_of(prompt, LONG_QUOTE[:80]), LONG_QUOTE)])
        )

    use(models, long)
    body = http.post("/v1/ask", json={"question": "left engine lost power ridge"}).json()
    assert body["refused"] is False
    (c,) = body["citations"]
    assert c["quote_truncated"] is True
    assert c["quote"] == " ".join(LONG_SENTENCES[:4])


def test_answered_quote_is_not_marked_truncated(
    client: tuple[TestClient, list[FakeAnswerModel]],
) -> None:
    http, models = client
    use(models, good)
    body = http.post("/v1/ask", json={"question": "N97HA ice descent"}).json()
    assert body["citations"][0]["quote_truncated"] is False


def test_refused_is_200(client: tuple[TestClient, list[FakeAnswerModel]]) -> None:
    http, models = client
    use(models, reply(answerable=False))
    r = http.post("/v1/ask", json={"question": "What's a good recipe for banana bread?"})
    assert r.status_code == 200
    body = r.json()
    assert (body["refused"], body["refusal_reason"], body["citations"]) == (
        True,
        "model_refused",
        [],
    )
    assert body["answer"].startswith("I don't know.")


@pytest.mark.parametrize(
    "payload",
    [
        {"question": ""},
        {"question": "   "},
        {"question": "x" * 501},
        {"question": "Why?", "strategy": "keyword"},
        {"question": "Why?", "k": 0},
        {"question": "Why?", "k": 21},
        {"question": "Why?", "unknown": 1},
        {},
    ],
)
def test_bad_input_is_422_with_the_error_shape(
    client: tuple[TestClient, list[FakeAnswerModel]], payload: dict[str, object]
) -> None:
    http, models = client
    fake = use(models, good)
    r = http.post("/v1/ask", json=payload)
    assert r.status_code == 422
    body = r.json()
    assert set(body) == {"request_id", "error"}
    assert body["error"]["code"] == "invalid_request" and body["error"]["message"]
    assert fake.calls == []


def test_provider_unavailable_is_503_with_retry_after(
    client: tuple[TestClient, list[FakeAnswerModel]],
) -> None:
    http, models = client
    use(models, ModelUnavailable("Daily request budget reached", retry_after=29.2))
    r = http.post("/v1/ask", json={"question": "N97HA ice"})
    assert r.status_code == 503
    assert r.headers["Retry-After"] == "30"
    assert r.json()["error"]["code"] == "unavailable"


def test_model_bug_is_500_without_internals(
    client: tuple[TestClient, list[FakeAnswerModel]],
) -> None:
    http, models = client
    use(models, ModelError("HTTP 400: Invalid JSON schema; key=***"))
    r = http.post("/v1/ask", json={"question": "N97HA ice"})
    assert r.status_code == 500
    assert r.json()["error"] == {"code": "internal_error", "message": "Something went wrong."}


def test_unexpected_error_is_500_without_a_stack_trace(
    client: tuple[TestClient, list[FakeAnswerModel]],
) -> None:
    http, models = client
    use(models, RuntimeError("secret internal detail"))
    r = http.post("/v1/ask", json={"question": "N97HA ice"})
    assert r.status_code == 500
    assert "secret" not in r.text and "Traceback" not in r.text


def test_health_still_works(client: tuple[TestClient, list[FakeAnswerModel]]) -> None:
    http, _ = client
    assert http.get("/healthz").json()["status"] == "ok"


def test_rerank_is_on_by_default_and_reported(
    client: tuple[TestClient, list[FakeAnswerModel]],
) -> None:
    http, models = client
    use(models, good)
    body = http.post("/v1/ask", json={"question": "N97HA ice descent"}).json()
    rr = body["retrieval"]["rerank"]
    assert (rr["applied"], rr["fallback"]) == (True, None)
    assert len(RERANKER["model"].calls) == 1
    assert "rerank" in body["usage"]["latency_ms"]


@pytest.mark.parametrize(
    "failure", [ModelUnavailable("HTTP 503 high demand"), ModelUnavailable("HTTP 429"),
                ModelError("HTTP 400"), "not json"],
)  # fmt: skip
def test_a_rerank_failure_still_answers_with_200(
    client: tuple[TestClient, list[FakeAnswerModel]], failure: Script
) -> None:
    """D-032: a failed rerank is never a 503, a 500 or a refusal: the vector top 10 is used."""
    http, models = client
    use(models, good)
    off = http.post("/v1/ask", json={"question": "N97HA ice descent", "rerank": False}).json()
    RERANKER["model"] = FakeAnswerModel(failure)
    use(models, good)
    r = http.post("/v1/ask", json={"question": "N97HA ice descent"})
    assert r.status_code == 200
    body = r.json()
    assert body["refused"] is False and body["answer"] == "Ice built up on the airplane. [1]"
    assert body["retrieval"]["rerank"]["applied"] is False
    assert body["retrieval"]["rerank"]["fallback"] in {"unavailable", "model_error", "bad_output"}
    assert body["retrieval"]["chunk_ids"] == off["retrieval"]["chunk_ids"]


def test_rerank_can_be_turned_off_per_request(
    client: tuple[TestClient, list[FakeAnswerModel]],
) -> None:
    http, models = client
    use(models, good)
    body = http.post("/v1/ask", json={"question": "N97HA ice descent", "rerank": False}).json()
    assert body["retrieval"]["rerank"] is None and RERANKER["model"].calls == []
