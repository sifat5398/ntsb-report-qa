"""GeminiAnswerModel against httpx.MockTransport, the answer cache and the factory.
No network, no real key (netguard)."""

import json
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
import pytest

from app.config import get_settings
from app.embedding.budget import DailyBudget
from app.generation.cache import AnswerCache, CachedAnswerModel, cache_key
from app.generation.factory import gemini_answer_model
from app.generation.gemini import GeminiAnswerModel, answer_budget
from app.generation.model import FakeAnswerModel, ModelError, ModelUnavailable
from app.generation.output import ANSWER_SCHEMA

KEY = "test-key-NOT-REAL-456"
MODEL = "gemini-test-flash-lite"
Handler = Callable[[httpx.Request], httpx.Response]


def ok(text: str = '{"answerable": false, "claims": []}', **extra: Any) -> httpx.Response:
    return httpx.Response(
        200,
        json={
            "candidates": [
                {"content": {"parts": [{"text": text}]}, "finishReason": "STOP", **extra}
            ],
            "usageMetadata": {"promptTokenCount": 1200, "candidatesTokenCount": 40},
        },
    )


def error(status: int, message: str, **extra: Any) -> httpx.Response:
    return httpx.Response(status, json={"error": {"code": status, "message": message, **extra}})


DAILY = error(
    429,
    "quota",
    details=[{"violations": [{"quotaId": "GenerateRequestsPerDayPerProjectPerModel-FreeTier"}]}],
)


class Recorder:
    def __init__(self, *responses: httpx.Response | Exception) -> None:
        self.responses = list(responses)
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        nxt = self.responses.pop(0) if len(self.responses) > 1 else self.responses[0]
        if isinstance(nxt, Exception):
            raise nxt
        return nxt


def make(rec: Recorder, **kwargs: Any) -> tuple[GeminiAnswerModel, list[float]]:
    sleeps: list[float] = []
    model = GeminiAnswerModel(
        KEY,
        model=MODEL,
        budget=kwargs.pop("budget", None) or DailyBudget(None, 10**6),
        max_requests_per_run=kwargs.pop("cap", 10),
        client=httpx.Client(transport=httpx.MockTransport(rec)),
        sleep=sleeps.append,
        jitter=lambda: 0.5,
        **kwargs,
    )
    return model, sleeps


def test_request_shape_settings_and_key_in_header() -> None:
    rec = Recorder(ok())
    model, _ = make(rec)
    reply = model.generate("SYSTEM", "PROMPT", ANSWER_SCHEMA)
    (req,) = rec.requests
    assert str(req.url).endswith(f"/v1beta/models/{MODEL}:generateContent")
    assert KEY not in str(req.url) and req.headers["x-goog-api-key"] == KEY
    body = json.loads(req.content)
    assert body["systemInstruction"] == {"parts": [{"text": "SYSTEM"}]}
    assert body["contents"] == [{"role": "user", "parts": [{"text": "PROMPT"}]}]
    assert body["generationConfig"] == {
        "temperature": 0.0,
        "maxOutputTokens": 1024,
        "responseMimeType": "application/json",
        "responseJsonSchema": ANSWER_SCHEMA,
    }
    assert (reply.text, reply.tokens_in, reply.tokens_out, reply.finish_reason) == (
        '{"answerable": false, "claims": []}',
        1200,
        40,
        "STOP",
    )


def test_older_schema_field_can_be_chosen() -> None:
    rec = Recorder(ok())
    make(rec, schema_field="responseSchema")[0].generate("s", "p", ANSWER_SCHEMA)
    assert "responseSchema" in json.loads(rec.requests[0].content)["generationConfig"]


def test_timeout_is_30_seconds_by_default() -> None:
    model = GeminiAnswerModel(KEY, model=MODEL, budget=DailyBudget(None), max_requests_per_run=1)
    assert model.client.timeout.read == 30.0
    assert "test-key" not in repr(model)


def test_thought_parts_are_not_the_answer_and_blocked_reply_is_empty_text() -> None:
    parts = {"parts": [{"text": "thinking...", "thought": True}, {"text": "{}"}]}
    rec = Recorder(
        httpx.Response(200, json={"candidates": [{"content": parts}]}),
        httpx.Response(200, json={"promptFeedback": {"blockReason": "SAFETY"}}),
    )
    model, _ = make(rec)
    assert model.generate("s", "p", ANSWER_SCHEMA).text == "{}"
    blocked = model.generate("s", "p", ANSWER_SCHEMA)
    assert (blocked.text, blocked.finish_reason) == ("", "SAFETY")


def test_retries_429_and_5xx_then_succeeds() -> None:
    rec = Recorder(error(429, "slow down"), error(503, "busy"), ok())
    model, sleeps = make(rec)
    model.generate("s", "p", ANSWER_SCHEMA)
    assert len(rec.requests) == 3 and sleeps == [2.0, 4.0]
    assert model.requests_sent == 3


def test_gives_up_after_3_attempts_as_unavailable() -> None:
    rec = Recorder(error(500, "down"))
    model, _ = make(rec)
    with pytest.raises(ModelUnavailable, match="after 3 attempts"):
        model.generate("s", "p", ANSWER_SCHEMA)
    assert len(rec.requests) == 3


def test_network_error_is_retried() -> None:
    rec = Recorder(httpx.ConnectError("boom"), ok())
    model, _ = make(rec)
    model.generate("s", "p", ANSWER_SCHEMA)
    assert len(rec.requests) == 2


def test_daily_quota_stops_at_once() -> None:
    rec = Recorder(DAILY)
    model, sleeps = make(rec)
    with pytest.raises(ModelUnavailable, match="daily quota"):
        model.generate("s", "p", ANSWER_SCHEMA)
    assert len(rec.requests) == 1 and sleeps == []


def test_bad_request_is_a_bug_not_retried_and_key_scrubbed() -> None:
    rec = Recorder(error(400, f"Invalid JSON schema; key={KEY}"))
    model, _ = make(rec)
    with pytest.raises(ModelError) as info:
        model.generate("s", "p", ANSWER_SCHEMA)
    assert not isinstance(info.value, ModelUnavailable)
    assert KEY not in str(info.value) and "***" in str(info.value)
    assert len(rec.requests) == 1


def test_request_cap_counts_retries() -> None:
    rec = Recorder(error(503, "busy"))
    model, _ = make(rec, cap=2)
    with pytest.raises(ModelUnavailable, match="cap reached"):
        model.generate("s", "p", ANSWER_SCHEMA)
    assert len(rec.requests) == 2


def test_daily_request_budget_is_charged_before_sending_and_stops() -> None:
    now = datetime(2026, 12, 10, 18, 0, tzinfo=UTC)
    budget = answer_budget(None, limit=2)
    budget.now = lambda: now
    rec = Recorder(ok())
    model, _ = make(rec, budget=budget)
    model.generate("s", "p", ANSWER_SCHEMA)
    model.generate("s", "p", ANSWER_SCHEMA)
    stop = "Daily request budget reached: 2 of 2 requests"
    with pytest.raises(ModelUnavailable, match=stop) as info:
        model.generate("s", "p", ANSWER_SCHEMA)
    assert len(rec.requests) == 2  # the third was never sent
    assert info.value.retry_after is not None and info.value.retry_after > 0
    assert "limit is 500" in str(info.value)


def test_empty_key_or_model_is_refused() -> None:
    with pytest.raises(ModelError, match="empty"):
        GeminiAnswerModel(" ", model=MODEL, budget=DailyBudget(None), max_requests_per_run=1)
    with pytest.raises(ModelError, match="ANSWER_MODEL"):
        GeminiAnswerModel(KEY, model="", budget=DailyBudget(None), max_requests_per_run=1)


def test_cache_returns_the_same_reply_without_a_second_call(tmp_path: Path) -> None:
    cache = AnswerCache(tmp_path / "answers.sqlite")
    fake = FakeAnswerModel('{"answerable": false, "claims": []}')
    model = CachedAnswerModel(fake, cache, "temperature=0")
    first = model.generate("s", "p", ANSWER_SCHEMA)
    second = model.generate("s", "p", ANSWER_SCHEMA)
    assert (first.cached, second.cached, second.text) == (False, True, first.text)
    assert len(fake.calls) == 1 and (model.hits, model.misses) == (1, 1)
    model.generate("s", "another prompt", ANSWER_SCHEMA)
    assert len(fake.calls) == 2
    cache.close()


def test_cache_key_depends_on_model_settings_and_prompts() -> None:
    base = cache_key("m", "t=0", "s", "p")
    assert base == cache_key("m", "t=0", "s", "p")
    assert (
        len(
            {
                base,
                cache_key("m2", "t=0", "s", "p"),
                cache_key("m", "t=1", "s", "p"),
                cache_key("m", "t=0", "s2", "p"),
                cache_key("m", "t=0", "s", "p2"),
            }
        )
        == 5
    )


def test_factory_needs_key_and_model(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cache = AnswerCache(tmp_path / "a.sqlite")
    with pytest.raises(ModelError, match="GEMINI_API_KEY"):
        gemini_answer_model(get_settings(), cache)
    monkeypatch.setenv("GEMINI_API_KEY", KEY)
    monkeypatch.setenv("ANSWER_MODEL", "")
    get_settings.cache_clear()
    with pytest.raises(ModelError, match="ANSWER_MODEL"):
        gemini_answer_model(get_settings(), cache)
    monkeypatch.setenv("ANSWER_MODEL", MODEL)
    get_settings.cache_clear()
    cached, raw = gemini_answer_model(get_settings(), cache, max_requests=3)
    assert (cached.model_id, raw.max_requests_per_run, raw.budget.limit) == (MODEL, 3, 450)
    assert cached.settings == raw.settings_key()
    cache.close()


def test_every_failed_attempt_is_recorded_with_status_and_wait() -> None:
    rec = Recorder(error(503, "overloaded"), httpx.ReadTimeout("slow"), ok())
    model, sleeps = make(rec)
    model.generate("s", "p", ANSWER_SCHEMA)
    first, second = model.failed_attempts
    assert (first.attempt, first.status, first.delay_s) == (1, 503, 2.0)
    assert first.cause.startswith("HTTP 503: overloaded")
    assert (second.attempt, second.status, second.delay_s) == (2, None, 4.0)
    assert second.cause == "network error (ReadTimeout)"
    assert sleeps == [2.0, 4.0] and model.requests_sent == 3


def test_failures_that_stop_are_recorded_without_a_wait() -> None:
    for response in (DAILY, error(400, "bad schema"), error(500, "down")):
        model, _ = make(Recorder(response))
        with pytest.raises(ModelError):
            model.generate("s", "p", ANSWER_SCHEMA)
        assert model.failed_attempts[-1].delay_s is None
        assert model.failed_attempts[-1].status == response.status_code
