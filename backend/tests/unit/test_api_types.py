"""The frontend's types match the real API (D-035): app -> OpenAPI schema -> schema.ts."""

import copy
from collections.abc import Iterator
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.api.ask import get_answer_model, get_conn, get_embedder, get_rerank_model
from app.api.errors import ErrorBody
from app.api.export_types import TYPES_PATH, render, ts_type
from app.config import Settings
from app.corpus.manifest import REPO_ROOT
from app.guardrails import middleware
from app.main import app


@pytest.fixture
def http() -> Iterator[TestClient]:
    for dependency in (get_conn, get_embedder, get_answer_model, get_rerank_model):
        app.dependency_overrides[dependency] = lambda: None
    app.state.question_limiter = None
    try:
        yield TestClient(app)
    finally:
        app.dependency_overrides.clear()
        app.state.question_limiter = None


def test_the_committed_types_are_the_types_of_the_app() -> None:
    committed = TYPES_PATH.read_text(encoding="utf-8")
    assert committed == render(app.openapi()), "run `make api-types`"


def _ask_body(schema: dict[str, Any]) -> dict[str, Any]:
    post = schema["paths"]["/v1/ask"]["post"]
    body: dict[str, Any] = post["requestBody"]["content"]["application/json"]["schema"]
    return body


def test_the_page_knows_the_exact_limit_messages() -> None:
    """All limits have the same code, so the page compares the message (D-035)."""
    page = (REPO_ROOT / "frontend" / "src" / "limits.ts").read_text(encoding="utf-8")
    for name, message in middleware._MESSAGES.items():
        assert f'  {name}: "{message}",\n' in page


@pytest.mark.parametrize(
    "body", [{}, {"question": ""}, {"question": " "}, {"question": "x" * 501}, {"question": "a\0b"}]
)
def test_a_422_about_the_question_starts_with_its_name(
    http: TestClient, body: dict[str, str]
) -> None:
    """The page shows its own text and looks only at this name (messages.ts, D-035)."""
    page = (REPO_ROOT / "frontend" / "src" / "messages.ts").read_text(encoding="utf-8")
    assert 'message.startsWith("question: ")' in page
    reply = http.post("/v1/ask", json=body)
    assert reply.status_code == 422
    assert reply.json()["error"]["message"].startswith("question: ")


@pytest.mark.parametrize("change", ["reply", "request", "path", "status"])
def test_any_drift_changes_the_types(change: str) -> None:
    schema = copy.deepcopy(app.openapi())
    if change == "reply":
        schema["components"]["schemas"]["CitationOut"]["properties"]["page"]["type"] = "string"
    elif change == "request":
        _ask_body(schema)["required"].append("k")
    elif change == "path":
        schema["paths"]["/v2/ask"] = schema["paths"].pop("/v1/ask")
    else:
        del schema["paths"]["/v1/ask"]["post"]["responses"]["429"]
    assert render(schema) != render(app.openapi())


def test_an_unknown_kind_is_an_error() -> None:
    with pytest.raises(ValueError, match="no TypeScript type"):
        ts_type({"oneOf": [{"type": "string"}]})


def test_real_errors_have_the_documented_shape(http: TestClient) -> None:
    documented = app.openapi()["paths"]["/v1/ask"]["post"]["responses"]
    big = "x" * (Settings().ask_max_body_bytes + 1)
    replies = [http.post("/v1/ask", content=big)]
    replies += [http.post("/v1/ask", json={}) for _ in range(Settings().ask_per_minute_per_ip + 1)]
    assert {r.status_code for r in replies} == {413, 422, 429}
    for r in replies:
        assert str(r.status_code) in documented
        assert ErrorBody.model_validate(r.json()).model_dump() == r.json()  # no extra field
