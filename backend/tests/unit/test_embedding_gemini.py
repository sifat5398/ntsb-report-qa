"""GeminiEmbedder against httpx.MockTransport: no network, no real key."""

import json
from collections.abc import Callable

import httpx
import pytest

from app.embedding.base import (
    DailyBudgetExceeded,
    DailyQuotaExceeded,
    EmbeddingError,
    RequestBudgetExceeded,
)
from app.embedding.budget import DailyBudget
from app.embedding.gemini import GeminiEmbedder
from app.embedding.ratelimit import RateLimiter

KEY = "test-key-NOT-REAL-123"
Handler = Callable[[httpx.Request], httpx.Response]


def ok(request: httpx.Request) -> httpx.Response:
    n = len(json.loads(request.content)["requests"])
    return httpx.Response(200, json={"embeddings": [{"values": [3.0, 4.0]} for _ in range(n)]})


def error(status: int, message: str, **extra: object) -> httpx.Response:
    return httpx.Response(status, json={"error": {"code": status, "message": message, **extra}})


class Recorder:
    def __init__(self, *responses: Handler | httpx.Response) -> None:
        self.responses = list(responses)
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        nxt = self.responses.pop(0) if len(self.responses) > 1 else self.responses[0]
        return nxt if isinstance(nxt, httpx.Response) else nxt(request)


def make(recorder: Recorder, **kwargs: object) -> tuple[GeminiEmbedder, list[float]]:
    sleeps: list[float] = []
    budget = kwargs.pop("budget", None) or DailyBudget(None, 10**6)
    embedder = GeminiEmbedder(
        KEY,
        budget=budget,  # type: ignore[arg-type]
        dimensions=2,
        client=httpx.Client(transport=httpx.MockTransport(recorder)),
        limiter=RateLimiter(10**6, 10**9, sleep=lambda s: None),
        sleep=sleeps.append,
        jitter=lambda: 0.5,  # factor exactly 1.0 -> 2, 4, 8, ...
        **kwargs,  # type: ignore[arg-type]
    )
    return embedder, sleeps


def test_request_format_and_key_in_header_not_url() -> None:
    rec = Recorder(ok)
    embedder, _ = make(rec)
    vectors = embedder.embed_raw(["alpha", "beta"], "RETRIEVAL_DOCUMENT")
    assert vectors == [[3.0, 4.0], [3.0, 4.0]]  # raw: NOT normalized here
    (req,) = rec.requests
    assert req.method == "POST"
    assert str(req.url) == (
        "https://generativelanguage.googleapis.com/v1beta/models/"
        "gemini-embedding-001:batchEmbedContents"
    )
    assert req.headers["x-goog-api-key"] == KEY
    assert KEY not in str(req.url)
    body = json.loads(req.content)
    assert body["requests"][1] == {
        "model": "models/gemini-embedding-001",
        "content": {"parts": [{"text": "beta"}]},
        "taskType": "RETRIEVAL_DOCUMENT",
        "outputDimensionality": 2,
    }


def test_query_task_type_is_sent() -> None:
    rec = Recorder(ok)
    embedder, _ = make(rec)
    embedder.embed_raw(["why?"], "RETRIEVAL_QUERY")
    assert json.loads(rec.requests[0].content)["requests"][0]["taskType"] == "RETRIEVAL_QUERY"


def test_batches_split_by_count_and_by_estimated_tokens() -> None:
    rec = Recorder(ok)
    embedder, _ = make(rec, max_batch_texts=3, max_batch_tokens=1000)
    embedder.embed_raw(["a"] * 7, "RETRIEVAL_DOCUMENT")
    assert [len(json.loads(r.content)["requests"]) for r in rec.requests] == [3, 3, 1]
    rec2 = Recorder(ok)
    embedder2, _ = make(rec2, max_batch_tokens=1000)
    embedder2.embed_raw(["x" * 1800] * 3, "RETRIEVAL_DOCUMENT")  # ~601 tokens each
    assert len(rec2.requests) == 3


def test_429_then_success_is_retried_with_backoff() -> None:
    rec = Recorder(error(429, "Resource exhausted"), error(503, "Unavailable"), ok)
    embedder, sleeps = make(rec)
    assert embedder.embed_raw(["a"], "RETRIEVAL_DOCUMENT") == [[3.0, 4.0]]
    assert sleeps == [2.0, 4.0]
    assert embedder.requests_sent == 3  # retries count


def test_server_suggested_delay_is_honoured() -> None:
    rec = Recorder(httpx.Response(429, headers={"retry-after": "7"}, json={}), ok)
    embedder, sleeps = make(rec)
    embedder.embed_raw(["a"], "RETRIEVAL_DOCUMENT")
    retry_info = error(
        429,
        "slow down",
        details=[{"@type": "type.googleapis.com/google.rpc.RetryInfo", "retryDelay": "13s"}],
    )
    rec2 = Recorder(retry_info, ok)
    embedder2, sleeps2 = make(rec2)
    embedder2.embed_raw(["a"], "RETRIEVAL_DOCUMENT")
    assert (sleeps, sleeps2) == ([7.0], [13.0])


def test_network_error_is_retried() -> None:
    calls = {"n": 0}

    def flaky(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        if calls["n"] == 1:
            raise httpx.ConnectError("boom", request=request)
        return ok(request)

    embedder, sleeps = make(Recorder(flaky))
    assert embedder.embed_raw(["a"], "RETRIEVAL_DOCUMENT") == [[3.0, 4.0]]
    assert sleeps == [2.0]


def test_400_is_not_retried() -> None:
    rec = Recorder(error(400, "Invalid JSON payload"))
    embedder, sleeps = make(rec)
    with pytest.raises(EmbeddingError, match="not retried"):
        embedder.embed_raw(["a", "b"], "RETRIEVAL_DOCUMENT")
    assert (len(rec.requests), sleeps) == (1, [])


def test_daily_quota_429_stops_immediately() -> None:
    daily = error(
        429,
        "Quota exceeded",
        details=[{"violations": [{"quotaId": "EmbedContentRequestsPerDayPerProjectPerModel"}]}],
    )
    rec = Recorder(daily)
    embedder, sleeps = make(rec)
    with pytest.raises(DailyQuotaExceeded):
        embedder.embed_raw(["a"], "RETRIEVAL_DOCUMENT")
    assert (len(rec.requests), sleeps) == (1, [])


def test_gives_up_after_max_attempts() -> None:
    rec = Recorder(error(503, "Unavailable"))
    embedder, sleeps = make(rec, max_attempts=3)
    with pytest.raises(EmbeddingError, match="after 3 attempts"):
        embedder.embed_raw(["a"], "RETRIEVAL_DOCUMENT")
    assert (len(rec.requests), sleeps) == (3, [2.0, 4.0])


def test_request_cap_counts_retries_and_stops() -> None:
    rec = Recorder(error(503, "Unavailable"), ok)
    embedder, _ = make(rec, max_requests_per_run=2, max_batch_texts=1)
    with pytest.raises(RequestBudgetExceeded, match="2 per run"):
        embedder.embed_raw(["a", "b"], "RETRIEVAL_DOCUMENT")  # 503 + ok = 2, then capped
    assert len(rec.requests) == 2


def test_every_text_is_charged_to_the_daily_budget_retries_included() -> None:
    budget = DailyBudget(None, 100)
    rec = Recorder(error(503, "Unavailable"), ok)
    embedder, _ = make(rec, budget=budget)
    embedder.embed_raw(["a", "b", "c"], "RETRIEVAL_DOCUMENT")  # 2 HTTP calls of 3 texts
    assert (embedder.requests_sent, embedder.texts_sent, budget.used_today()) == (2, 6, 6)


def test_daily_budget_stop_sends_nothing_more() -> None:
    budget = DailyBudget(None, 5)
    rec = Recorder(ok)
    embedder, _ = make(rec, budget=budget, max_batch_texts=3)
    with pytest.raises(DailyBudgetExceeded, match="3 of 5 texts"):
        embedder.embed_raw(["a", "b", "c", "d", "e", "f"], "RETRIEVAL_DOCUMENT")
    assert len(rec.requests) == 1  # the second batch (3 > 2 left) was never sent
    assert budget.used_today() == 3


def test_batch_size_never_exceeds_the_limiters_texts_per_minute() -> None:
    embedder = GeminiEmbedder(
        KEY, budget=DailyBudget(None), limiter=RateLimiter(10), max_batch_texts=100
    )
    assert embedder.max_batch_texts == 10


def test_batch_rejected_as_too_large_is_halved() -> None:
    def picky(request: httpx.Request) -> httpx.Response:
        if len(json.loads(request.content)["requests"]) > 2:
            return error(400, "* BatchEmbedContentsRequest.requests: at most 2 requests allowed")
        return ok(request)

    rec = Recorder(picky)
    embedder, _ = make(rec)
    assert len(embedder.embed_raw(["a", "b", "c", "d"], "RETRIEVAL_DOCUMENT")) == 4
    assert [len(json.loads(r.content)["requests"]) for r in rec.requests] == [4, 2, 2]
    assert embedder.max_batch_texts == 2


def test_wrong_number_of_vectors_is_an_error() -> None:
    rec = Recorder(httpx.Response(200, json={"embeddings": [{"values": [1.0, 0.0]}]}))
    embedder, _ = make(rec)
    with pytest.raises(EmbeddingError, match="1 vectors for 2 texts"):
        embedder.embed_raw(["a", "b"], "RETRIEVAL_DOCUMENT")


def test_unexpected_response_shape_is_an_error() -> None:
    embedder, _ = make(Recorder(httpx.Response(200, json={"something": []})))
    with pytest.raises(EmbeddingError, match="Unexpected Gemini response shape"):
        embedder.embed_raw(["a"], "RETRIEVAL_DOCUMENT")


@pytest.mark.parametrize("status", [400, 403, 429, 503])
def test_key_never_appears_in_errors_or_repr(status: int) -> None:
    echo = error(status, f"API key not valid: {KEY}")
    embedder, _ = make(Recorder(echo), max_attempts=1)
    with pytest.raises(EmbeddingError) as exc:
        embedder.embed_raw(["a"], "RETRIEVAL_DOCUMENT")
    assert KEY not in str(exc.value)
    assert "***" in str(exc.value)
    assert KEY not in repr(embedder)


def test_empty_key_is_refused() -> None:
    with pytest.raises(EmbeddingError, match="empty"):
        GeminiEmbedder("  ", budget=DailyBudget(None))


def test_settings_hide_the_key(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.config import Settings

    monkeypatch.setenv("GEMINI_API_KEY", KEY)
    settings = Settings(_env_file=None)  # type: ignore[call-arg]
    assert settings.gemini_api_key is not None
    assert KEY not in repr(settings)
    assert KEY not in str(settings.model_dump())


def test_failed_attempts_are_recorded_with_their_cause() -> None:
    rec = Recorder(error(429, "Resource exhausted"), error(503, "Unavailable"), ok)
    embedder, _ = make(rec)
    embedder.embed_raw(["a"], "RETRIEVAL_DOCUMENT")
    assert embedder.failures == ["HTTP 429: Resource exhausted", "HTTP 503: Unavailable"]
    assert embedder.requests_sent == 3
