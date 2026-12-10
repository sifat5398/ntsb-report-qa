"""GroqJudgeModel against httpx.MockTransport, the token ledger and the pacer.
No network, no real key (netguard)."""

import json
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
import pytest

from app.config import DEFAULT_JUDGE_LEDGER_PATH, get_settings
from app.evaluation.groq import (
    GroqJudgeModel,
    JudgeBudgetExceeded,
    TokenLedger,
    TokenPacer,
    estimate_tokens,
)
from app.generation.cache import AnswerCache, CachedAnswerModel
from app.generation.model import ModelError, ModelUnavailable

KEY = "gsk-fake-secret-key"
SCHEMA = {"type": "object", "properties": {}, "additionalProperties": False}


def ok(content: str = '{"verdicts": []}', total: int = 900) -> httpx.Response:
    return httpx.Response(
        200,
        json={
            "model": "openai/gpt-oss-120b",
            "choices": [{"message": {"content": content, "reasoning": "hmm"},
                         "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 600, "completion_tokens": total - 600,
                      "total_tokens": total},
        },
        headers={"x-ratelimit-remaining-tokens": "7100", "x-ratelimit-limit-tokens": "8000"},
    )  # fmt: skip


def err(status: int, message: str, headers: dict[str, str] | None = None) -> httpx.Response:
    return httpx.Response(status, json={"error": {"message": message}}, headers=headers or {})


class FakeClock:
    def __init__(self) -> None:
        self.t = 1000.0
        self.slept: list[float] = []

    def __call__(self) -> float:
        return self.t

    def sleep(self, s: float) -> None:
        self.slept.append(s)
        self.t += s


def make(
    handler: Callable[[httpx.Request], httpx.Response],
    *,
    ledger: TokenLedger | None = None,
    cap: int = 10,
    clock: FakeClock | None = None,
) -> tuple[GroqJudgeModel, list[httpx.Request]]:
    seen: list[httpx.Request] = []

    def record(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return handler(request)

    c = clock or FakeClock()
    model = GroqJudgeModel(
        KEY,
        model="openai/gpt-oss-120b",
        ledger=ledger or TokenLedger(None),
        max_requests_per_run=cap,
        pacer=TokenPacer(clock=c, sleep=c.sleep),
        client=httpx.Client(transport=httpx.MockTransport(record)),
        sleep=c.sleep,
        jitter=lambda: 0.5,
    )
    return model, seen


def test_request_shape_key_in_header_and_usage_read() -> None:
    model, seen = make(lambda r: ok('{"verdicts": []}', total=900))
    reply = model.generate("sys", "user prompt", SCHEMA)
    (req,) = seen
    assert str(req.url) == "https://api.groq.com/openai/v1/chat/completions"
    assert req.headers["authorization"] == f"Bearer {KEY}" and KEY not in str(req.url)
    body: dict[str, Any] = json.loads(req.content)
    assert body["model"] == "openai/gpt-oss-120b" and body["temperature"] == 0.0
    assert body["max_completion_tokens"] == 2048 and body["reasoning_effort"] == "low"
    assert body["response_format"] == {
        "type": "json_schema",
        "json_schema": {"name": "judgement", "strict": True, "schema": SCHEMA},
    }
    assert [m["role"] for m in body["messages"]] == ["system", "user"]
    assert reply.text == '{"verdicts": []}'  # the reasoning field is not the answer
    assert (reply.tokens_in, reply.tokens_out, reply.finish_reason) == (600, 300, "stop")
    assert model.last_rate_headers["x-ratelimit-remaining-tokens"] == "7100"
    assert KEY not in repr(model)


def test_ledger_reserves_the_estimate_then_keeps_the_reported_tokens() -> None:
    ledger = TokenLedger(None, limit=150_000)
    model, _ = make(lambda r: ok(total=900), ledger=ledger)
    model.generate("sys", "x" * 300, SCHEMA)
    assert ledger.used_today() == 900 and ledger.calls_today() == 1
    assert model.tokens_reported == 900


def test_the_daily_token_stop_sends_nothing() -> None:
    ledger = TokenLedger(None, limit=2_000)  # the estimate alone is over 2,048
    model, seen = make(lambda r: ok(), ledger=ledger)
    with pytest.raises(JudgeBudgetExceeded, match="judge token budget"):
        model.generate("sys", "prompt", SCHEMA)
    assert seen == [] and ledger.used_today() == 0
    assert isinstance(JudgeBudgetExceeded("x"), ModelUnavailable)


def test_the_ledger_counts_by_utc_day_and_survives_a_restart(tmp_path: Path) -> None:
    path = tmp_path / "judge.sqlite"
    day1 = TokenLedger(path, now=lambda: datetime(2026, 12, 11, 23, 0, tzinfo=UTC))
    d = day1.reserve(5_000)
    day1.settle(d, 5_000, 1_200)
    day1.close()
    again = TokenLedger(path, now=lambda: datetime(2026, 12, 11, 23, 30, tzinfo=UTC))
    assert again.used_today() == 1_200
    tomorrow = TokenLedger(path, now=lambda: datetime(2026, 12, 12, 0, 1, tzinfo=UTC))
    assert tomorrow.used_today() == 0


def test_request_cap_counts_retries() -> None:
    model, seen = make(lambda r: err(503, "busy"), cap=2)
    with pytest.raises(ModelUnavailable, match="cap reached"):
        model.generate("sys", "p", SCHEMA)
    assert len(seen) == 2 and len(model.failed_attempts) == 2


def test_a_per_minute_429_waits_as_told_then_succeeds() -> None:
    replies = iter(
        [
            err(429, "Rate limit reached on tokens per minute (TPM): Limit 8000. "
                     "Please try again in 1.5s."),
            ok(),
        ]
    )  # fmt: skip
    clock = FakeClock()
    model, seen = make(lambda r: next(replies), clock=clock)
    model.generate("sys", "p", SCHEMA)
    assert len(seen) == 2 and 1.5 in clock.slept
    assert model.failed_attempts[0].status == 429


def test_a_daily_429_stops_at_once() -> None:
    model, seen = make(lambda r: err(429, "Rate limit reached on tokens per day (TPD)"))
    with pytest.raises(ModelUnavailable, match="daily limit"):
        model.generate("sys", "p", SCHEMA)
    assert len(seen) == 1


def test_a_400_is_not_retried_and_the_key_is_scrubbed() -> None:
    model, seen = make(lambda r: err(400, f"bad request for key {KEY}"))
    with pytest.raises(ModelError) as info:
        model.generate("sys", "p", SCHEMA)
    assert len(seen) == 1 and KEY not in str(info.value) and "***" in str(info.value)
    assert not isinstance(info.value, ModelUnavailable)


def test_the_pacer_waits_when_a_minute_is_full() -> None:
    clock = FakeClock()
    pacer = TokenPacer(7_000, clock=clock, sleep=clock.sleep)
    pacer.wait_for(4_000)
    pacer.record(4_000)
    pacer.wait_for(3_000)  # 7,000 fits
    pacer.record(3_000)
    assert clock.slept == []
    pacer.wait_for(1)  # the window is full: wait until the first call is 60 s old
    assert len(clock.slept) == 1 and clock.slept[0] == pytest.approx(60.1)
    pacer.record(5_000)
    pacer.correct_last(10)
    assert pacer.sent[-1][1] == 10


def test_paced_by_reported_tokens_not_by_the_estimate() -> None:
    clock = FakeClock()
    model, seen = make(lambda r: ok(total=1_000), clock=clock)
    # Each estimate is about 2,049 tokens: by estimates, the 4th call would wait.
    # By reported tokens (1,000 each) the 5th still fits: 4,000 + 2,049 <= 7,000.
    for _ in range(5):
        model.generate("sys", "p", SCHEMA)
    assert len(seen) == 5 and clock.slept == []
    model.generate("sys", "p", SCHEMA)  # 5,000 + 2,049 > 7,000: waits
    assert len(clock.slept) == 1


def test_the_cache_sends_once(tmp_path: Path) -> None:
    model, seen = make(lambda r: ok('{"verdicts": []}'))
    cached = CachedAnswerModel(model, AnswerCache(tmp_path / "judge.sqlite"), model.settings_key())
    first = cached.generate("sys", "p", SCHEMA)
    second = cached.generate("sys", "p", SCHEMA)
    assert len(seen) == 1 and not first.cached and second.cached
    assert "reasoning_effort=low" in model.settings_key()


def test_estimate_is_on_the_safe_side() -> None:
    assert estimate_tokens("a" * 30, "b" * 60, 2_048) == 30 + 2_048


def test_settings_point_the_judge_ledger_at_a_temp_file_in_tests() -> None:
    s = get_settings()
    assert s.judge_ledger_path != DEFAULT_JUDGE_LEDGER_PATH
    assert s.groq_api_key is None or s.groq_api_key.get_secret_value() == ""
    assert s.judge_daily_token_budget == 150_000 and s.judge_model == "openai/gpt-oss-120b"
