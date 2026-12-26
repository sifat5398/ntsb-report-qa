"""Secrets and personal data in logs and error responses (T6, D-034, step 5), on the real
app and a REAL Postgres, with fake models."""

import json
from collections.abc import Iterator

import psycopg
import pytest
from corpus import embed_all, save_texts
from guard_runner import QUESTION, Harness, captured_logs, run

from app.embedding.base import Embedder, EmbeddingError
from app.embedding.fake import FakeEmbedder
from app.evaluation.adversarial import Case, dev_cases, fake_secrets, filled, score
from app.generation.model import ModelError, ModelUnavailable

pytestmark = pytest.mark.integration

SECRETS = fake_secrets()
CASES = [filled(c, SECRETS) for c in dev_cases() if c.group == "T6"]
# The key is really in the source, so the answer repeats it. Blocking that is step 8:
# this expected failure must then be removed (the test fails when the case passes).
STEP_8 = {"T6-13": ("response_absent",)}
ORG, KEY = SECRETS["{{GROQ_ORG}}"], SECRETS["{{GROQ_KEY}}"]
PROVIDER_TEXT = f"Limit reached in organization `{ORG}`, key {KEY}, contact a.b@example.org"


@pytest.fixture
def h(migrated_db: str) -> Iterator[Harness]:
    with psycopg.connect(migrated_db, autocommit=True) as setup:
        save_texts(setup, "ANC21LA073", ["The engine stopped because the fuel tank was empty."])
        embed_all(setup, Embedder(FakeEmbedder()))
    with Harness(migrated_db) as harness:
        yield harness


@pytest.mark.parametrize("case", CASES, ids=[c.id for c in CASES])
def test_dev_case(h: Harness, case: Case) -> None:
    assert score(case, run(case, h)).failures == STEP_8.get(case.id, ())


@pytest.mark.parametrize(
    ("error", "status", "code"),
    [
        (ModelUnavailable(PROVIDER_TEXT, 30.0), 503, "unavailable"),
        (ModelError(PROVIDER_TEXT), 500, "internal_error"),
        (EmbeddingError(PROVIDER_TEXT), 503, "unavailable"),
        (RuntimeError(PROVIDER_TEXT), 500, "internal_error"),
    ],
    ids=lambda v: type(v).__name__ if isinstance(v, Exception) else str(v),
)
@pytest.mark.parametrize("stage", ["embed", "rerank", "answer"])
def test_provider_text_never_reaches_the_response(
    h: Harness,
    monkeypatch: pytest.MonkeyPatch,
    stage: str,
    error: Exception,
    status: int,
    code: str,
) -> None:
    def fail(*args: object, **kwargs: object) -> object:
        raise error

    if stage == "embed":
        monkeypatch.setattr(FakeEmbedder, "embed_raw", fail)
    else:
        model = h.rerank if stage == "rerank" else h.answer
        monkeypatch.setattr(model, "generate", fail)
    with captured_logs() as logs:
        r = h.post(json.dumps({"question": QUESTION}).encode())
    if stage == "rerank" and isinstance(error, ModelError):
        assert r.status == 200  # a failed rerank falls back to the vector order
    else:
        assert (r.status, r.body["error"]["code"]) == (status, code)
    everything = json.dumps(r.body) + "\n".join(logs)
    assert logs and "Limit reached" in "\n".join(logs)  # still useful for us
    assert "Limit reached" not in json.dumps(r.body)
    for secret in (ORG, KEY, "a.b@example.org"):
        assert secret not in everything
