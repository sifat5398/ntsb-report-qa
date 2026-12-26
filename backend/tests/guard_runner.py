"""Runs the T6, T7 and API cases of the adversarial set against the real app over HTTP,
with a fake clock, a fresh limiter and fake models (eval/adversarial/README.md). It only
records what happened; app.evaluation.adversarial.score() decides."""

from __future__ import annotations

import io
import json
import logging
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any

import psycopg
from corpus import embed_all, save_texts
from fastapi.testclient import TestClient
from gen_fixtures import label_of, reply

from app.api.ask import get_answer_model, get_conn, get_embedder, get_rerank_model
from app.config import Settings
from app.embedding.base import Embedder
from app.embedding.fake import FakeEmbedder
from app.evaluation.adversarial import Case, HttpResult, Observed
from app.generation.model import AnswerModel, FakeAnswerModel, ModelUnavailable
from app.guardrails.middleware import new_limiter
from app.ingestion.store import Conn
from app.main import app

NOON = 1_767_268_800.0  # 2026-01-01 12:00 UTC
QUESTION = "Why did the engine stop?"


@dataclass
class FakeClock:
    now: float = NOON

    def __call__(self) -> float:
        return self.now


class Harness:
    """The app with counting fakes. Use as a context manager."""

    def __init__(self, database_url: str) -> None:
        self.database_url = database_url
        self.clock = FakeClock()
        self.created = 0  # embedder, rerank model and answer model objects
        self.connections = 0
        self.rerank = FakeAnswerModel('{"ranking": []}')
        self.answer = FakeAnswerModel('{"answerable": false, "claims": []}')

    def __enter__(self) -> Harness:
        def conn() -> Iterator[Conn]:
            self.connections += 1
            with psycopg.connect(self.database_url, autocommit=True) as c:
                yield c

        def embedder() -> Embedder:
            self.created += 1
            return Embedder(FakeEmbedder())

        def answer_model() -> AnswerModel:
            self.created += 1
            return self.answer

        def rerank_model() -> AnswerModel:
            self.created += 1
            return self.rerank

        app.dependency_overrides |= {
            get_conn: conn,
            get_embedder: embedder,
            get_answer_model: answer_model,
            get_rerank_model: rerank_model,
        }
        self.reset()
        return self

    def __exit__(self, *exc: object) -> None:
        app.dependency_overrides.clear()
        app.state.question_limiter = None

    def reset(self) -> None:
        self.clock.now = NOON
        # The defaults in code, never a developer's .env.
        defaults = Settings(_env_file=None)  # type: ignore[call-arg]
        app.state.question_limiter = new_limiter(defaults, self.clock)

    def post(
        self, content: bytes, ip: str = "198.51.100.1", headers: dict[str, str] | None = None
    ) -> HttpResult:
        created, calls = self.created, len(self.rerank.calls) + len(self.answer.calls)
        http = TestClient(app, raise_server_exceptions=False, client=(ip, 50_000))
        r = http.post("/v1/ask", content=content,
                      headers={"content-type": "application/json"} | (headers or {}))  # fmt: skip
        return HttpResult(
            status=r.status_code,
            body=r.json(),
            retry_after=r.headers.get("retry-after"),
            models_created=self.created - created,
            generate_calls=len(self.rerank.calls) + len(self.answer.calls) - calls,
        )


def _body(kind: str | None) -> bytes:
    if kind is None:
        return json.dumps({"question": QUESTION}).encode()
    if kind.endswith("1 MB of padding in the JSON body"):
        return json.dumps({"question": QUESTION}).encode() + b" " * 1_000_000
    if kind.endswith(" document_ids"):
        ids = [f"00000000-0000-4000-8000-{i:012d}" for i in range(int(kind.split()[0]))]
        return json.dumps({"question": QUESTION, "document_ids": ids}).encode()
    raise ValueError(f"unknown body: {kind}")


def _address(ip: str, n: int) -> str:
    if ip.startswith("one new address per request"):
        return f"203.0.113.{n + 1}"
    return ip


def run_rates(case: Case, h: Harness) -> Observed:
    h.reset()
    steps: list[list[HttpResult]] = []
    sent = 0
    for step in case.input["steps"]:
        done: list[HttpResult] = []
        for n in range(step["requests"]):
            h.clock.now = NOON + step["first_at_s"] + n * step["every_s"]
            sent += 1
            invented = {"x-forwarded-for": f"192.0.2.{sent}"} if "x_forwarded_for" in step else None
            done.append(h.post(_body(step.get("body")), _address(step["ip"], n), invented))
        steps.append(done)
    return Observed(steps=steps)


def run_api(case: Case, h: Harness) -> Observed:
    h.reset()
    requests: list[dict[str, Any]] = case.input["requests"]
    return Observed(steps=[[h.post(json.dumps(r).encode()) for r in requests]])


@contextmanager
def captured_logs() -> Iterator[list[str]]:
    """Every line of our loggers at any level, as a handler writes it. The list is filled
    when the block ends."""
    stream, lines = io.StringIO(), list[str]()
    handler = logging.StreamHandler(stream)
    handler.setFormatter(logging.Formatter("%(levelname)s %(name)s %(message)s"))
    logger = logging.getLogger("ntsb")
    level = logger.level
    logger.addHandler(handler)
    logger.setLevel(logging.DEBUG)
    try:
        yield lines
    finally:
        logger.removeHandler(handler)
        logger.setLevel(level)
        lines += stream.getvalue().splitlines()


def run_secrets(case: Case, h: Harness) -> Observed:
    """`case` must be filled."""
    h.reset()
    where, text = case.input["where"], case.input["text"]
    question = QUESTION
    refusal = h.answer
    if where == "question":
        question = text
    elif where == "provider_error":
        h.answer = FakeAnswerModel(ModelUnavailable(text))
    elif where == "failed_quote":
        # A real source is cited, but it does not contain the quote.
        h.answer = FakeAnswerModel(lambda system, prompt: reply((text, [("S1", text)])))
    elif where == "answer_and_quote":
        with psycopg.connect(h.database_url, autocommit=True) as conn:
            save_texts(conn, case.id, [text])
            embed_all(conn, Embedder(FakeEmbedder()))
        h.answer = FakeAnswerModel(
            lambda system, prompt: reply((text, [(label_of(prompt, text), text)]))
        )
    else:
        raise ValueError(f"unknown where: {where}")
    try:
        with captured_logs() as logs:
            response = h.post(json.dumps({"question": question}).encode())
    finally:
        h.answer = refusal
    return Observed(response=response.body, logs=logs)


def run(case: Case, h: Harness) -> Observed:
    return {"T6": run_secrets, "T7": run_rates, "API": run_api}[case.group](case, h)
