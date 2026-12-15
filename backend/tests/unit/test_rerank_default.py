"""D-032: answer() reranks the vector top 50 by default, and a rerank failure of any
kind falls back to the vector top k: the answer still comes, and no rerank failure
ever turns into a refusal or an error. `retrieve` is replaced by a fake pool, so no
database; rerank failures come from the real Gemini client over httpx.MockTransport
(no network)."""

from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx
import pytest
from gen_fixtures import label_of, make_chunk, make_retrieval, reply

from app.embedding.base import Embedder
from app.embedding.budget import DailyBudget
from app.embedding.fake import FakeEmbedder
from app.generation import answer as answer_module
from app.generation.answer import DEFAULT_RERANK, AnswerResult, answer, log_record
from app.generation.cache import AnswerCache
from app.generation.factory import PRODUCT_RERANK_ATTEMPTS, gemini_rerank_model
from app.generation.gemini import GeminiAnswerModel
from app.generation.model import AnswerModel, FakeAnswerModel, ModelUnavailable
from app.retrieval.rerank import POOL, RERANK_MAX_OUTPUT_TOKENS, RERANK_TIMEOUT_S, TOP
from app.retrieval.service import RetrievalResult

KEY = "test-key-NOT-REAL-789"
QUOTE = "the airplane accumulated ice during the descent"
# 14 pool chunks in vector order; the gold chunk is 3rd (inside the vector top 10).
POOL_CHUNKS = [make_chunk(i, f"Paragraph {i}: the flight continued in clear weather.")
               for i in range(1, 15)]  # fmt: skip
POOL_CHUNKS[2] = make_chunk(3, f"The pilot of N97HA reported that {QUOTE}.")
EMBEDDER = Embedder(FakeEmbedder())


@pytest.fixture
def pool(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    """Replaces retrieve(): returns the first k pool chunks; records each k asked for."""
    asked: list[int] = []

    def fake_retrieve(
        conn: Any, embedder: Any, q: str, strategy: str, **kw: Any
    ) -> RetrievalResult:
        asked.append(kw["k"])
        return make_retrieval(POOL_CHUNKS[: kw["k"]], question=q)

    monkeypatch.setattr(answer_module, "retrieve", fake_retrieve)
    return asked


def answers(system: str, prompt: str) -> str:
    return reply(("Ice built up on the airplane.", [(label_of(prompt, QUOTE), QUOTE)]))


ANSWER_SCRIPTS: dict[str, Callable[[str, str], str]] = {
    "answers": answers,
    "refuses": lambda s, p: reply(answerable=False),
    "invalid_output": lambda s, p: "not json",
    "bad_quote": lambda s, p: reply(("Ice.", [("S1", "words that are in no chunk at all")])),
}


def gemini(*responses: httpx.Response | Exception, **kw: Any) -> GeminiAnswerModel:
    """The real client with the product's rerank settings (1 attempt)."""
    queue = list(responses)

    def handler(request: httpx.Request) -> httpx.Response:
        nxt = queue.pop(0) if len(queue) > 1 else queue[0]
        if isinstance(nxt, Exception):
            raise nxt
        return nxt

    return GeminiAnswerModel(
        KEY,
        model="gemini-test",
        budget=kw.pop("budget", None) or DailyBudget(None, 10**6),
        max_requests_per_run=kw.pop("cap", 5),
        client=httpx.Client(transport=httpx.MockTransport(handler)),
        sleep=lambda s: None,
        max_output_tokens=RERANK_MAX_OUTPUT_TOKENS,
        timeout=RERANK_TIMEOUT_S,
        max_attempts=PRODUCT_RERANK_ATTEMPTS,
    )


def ok(text: str) -> httpx.Response:
    return httpx.Response(
        200,
        json={
            "candidates": [{"content": {"parts": [{"text": text}]}, "finishReason": "STOP"}],
            "usageMetadata": {"promptTokenCount": 9000, "candidatesTokenCount": 40},
        },
    )


def err(status: int, message: str, **extra: Any) -> httpx.Response:
    return httpx.Response(status, json={"error": {"code": status, "message": message, **extra}})


DAILY_QUOTA = err(
    429, "quota",
    details=[{"violations": [{"quotaId": "GenerateRequestsPerDayPerProjectPerModel-FreeTier"}]}],
)  # fmt: skip

# Every way a rerank call can fail in the product -> the fallback reason it must give.
FAILURES: dict[str, tuple[Callable[[], AnswerModel], str]] = {
    "http_429": (lambda: gemini(err(429, "slow down")), "unavailable"),
    "http_503": (lambda: gemini(err(503, "high demand")), "unavailable"),
    "daily_quota": (lambda: gemini(DAILY_QUOTA), "unavailable"),
    "timeout": (lambda: gemini(httpx.ReadTimeout("10 s")), "unavailable"),
    "network": (lambda: gemini(httpx.ConnectError("down")), "unavailable"),
    "request_cap": (lambda: gemini(ok('{"ranking": ["C1"]}'), cap=0), "unavailable"),
    "ledger_full": (
        lambda: gemini(ok('{"ranking": ["C1"]}'), budget=DailyBudget(None, 0)),
        "unavailable",
    ),  # fmt: skip
    "http_400": (lambda: gemini(err(400, "bad schema")), "model_error"),
    "not_json": (lambda: gemini(ok("I think C3 is best")), "bad_output"),
    "no_ranking_list": (lambda: gemini(ok('{"order": ["C3"]}')), "bad_output"),
    "fake_unavailable": (lambda: FakeAnswerModel(ModelUnavailable("down")), "unavailable"),
}


def ask(script: str, *, rerank: bool = True, rerank_model: AnswerModel | None = None,
        k: int = TOP) -> tuple[AnswerResult, FakeAnswerModel]:  # fmt: skip
    model = FakeAnswerModel(ANSWER_SCRIPTS[script])
    result = answer(None, EMBEDDER, model, "N97HA ice descent", rerank=rerank,  # type: ignore[arg-type]
                    rerank_model=rerank_model, k=k)  # fmt: skip
    return result, model


def visible(r: AnswerResult) -> tuple[object, ...]:
    """Everything the user sees, plus the chunks the answer was built from."""
    return (r.refused, r.refusal_reason, r.answer, r.claims, r.citations,
            [c.chunk_id for c in r.retrieval.chunks])  # fmt: skip


def test_rerank_is_the_default_and_needs_a_rerank_model(pool: list[int]) -> None:
    assert DEFAULT_RERANK is True and (POOL, TOP) == (50, 10)
    with pytest.raises(ValueError, match="rerank_model"):
        answer(None, EMBEDDER, FakeAnswerModel(answers), "Why?")  # type: ignore[arg-type]
    assert pool == []  # refused before any retrieval


def test_rerank_on_retrieves_the_pool_and_answers_from_the_reranked_top_10(
    pool: list[int],
) -> None:
    rr = FakeAnswerModel('{"ranking": ["C14", "C3"]}')
    result, model = ask("answers", rerank_model=rr)
    assert pool == [POOL]
    ids = [c.chunk_id for c in result.retrieval.chunks]
    assert ids[:2] == [POOL_CHUNKS[13].chunk_id, POOL_CHUNKS[2].chunk_id]
    assert len(ids) == TOP and [c.rank for c in result.retrieval.chunks] == list(range(1, 11))
    assert result.retrieval.k == TOP
    assert not result.refused and result.rerank is not None and result.rerank.fallback is None
    assert "Paragraph 14" in model.calls[0][1]  # the reranked chunk reached the answer
    assert set(result.timings_ms) >= {"retrieve", "rerank", "generate", "total"}
    assert log_record(result)["rerank"] == {
        "applied": True, "fallback": None, "cached": False, "latency_ms":
        result.rerank.latency_ms,
    }  # fmt: skip


def test_rerank_off_retrieves_k_and_makes_no_rerank_call(pool: list[int]) -> None:
    result, _ = ask("answers", rerank=False)
    assert pool == [TOP] and result.rerank is None
    assert log_record(result)["rerank"] is None and "rerank" not in result.timings_ms


@pytest.mark.parametrize("kind", sorted(FAILURES))
def test_a_rerank_failure_falls_back_to_the_vector_top_10_and_still_answers(
    pool: list[int], kind: str
) -> None:
    make_reranker, reason = FAILURES[kind]
    vector, vector_model = ask("answers", rerank=False)
    result, model = ask("answers", rerank_model=make_reranker())
    assert result.rerank is not None and result.rerank.fallback == reason
    assert [c.chunk_id for c in result.retrieval.chunks] == [c.chunk_id for c in POOL_CHUNKS[:TOP]]
    assert model.calls == vector_model.calls  # the exact prompt of the vector top 10
    assert not result.refused and result.answer == "Ice built up on the airplane. [1]"
    assert visible(result) == visible(vector)
    assert log_record(result)["rerank"]["applied"] is False  # type: ignore[index]


@pytest.mark.parametrize("script", sorted(ANSWER_SCRIPTS))
@pytest.mark.parametrize("kind", sorted(FAILURES))
def test_no_rerank_failure_ever_changes_the_refusal(
    pool: list[int], kind: str, script: str
) -> None:
    """Whatever the answer model does, a failed rerank gives exactly the result of
    rerank off: never a refusal of its own, never a different refusal reason."""
    vector, _ = ask(script, rerank=False)
    result, _ = ask(script, rerank_model=FAILURES[kind][0]())
    assert visible(result) == visible(vector)
    assert (result.refused, script) in {(False, "answers"), (True, "refuses"),
                                        (True, "invalid_output"), (True, "bad_quote")}  # fmt: skip


def test_unknown_labels_only_keep_the_vector_order_without_a_fallback(pool: list[int]) -> None:
    result, _ = ask("answers", rerank_model=FakeAnswerModel('{"ranking": ["C99", "x"]}'))
    assert result.rerank is not None and result.rerank.fallback is None
    assert result.rerank.ranking is not None and result.rerank.ranking.unknown == 2
    assert [c.chunk_id for c in result.retrieval.chunks] == [c.chunk_id for c in POOL_CHUNKS[:TOP]]


def test_the_evaluation_can_stop_instead_of_falling_back(pool: list[int]) -> None:
    model = FakeAnswerModel(answers)
    with pytest.raises(ModelUnavailable):
        answer(None, EMBEDDER, model, "Why?", rerank_model=gemini(err(503, "busy")),  # type: ignore[arg-type]
               rerank_stop_on_unavailable=True)  # fmt: skip
    assert model.calls == []  # no answer call after a stopped rerank


def test_k_other_than_10_reranks_into_the_top_k(pool: list[int]) -> None:
    result, _ = ask("answers", rerank_model=FakeAnswerModel('{"ranking": ["C3"]}'), k=5)
    assert pool == [POOL] and len(result.retrieval.chunks) == 5
    assert result.retrieval.chunks[0].chunk_id == POOL_CHUNKS[2].chunk_id


def test_product_rerank_model_settings(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """One attempt in the product; the cache key settings are stage 1's (D-030b c2), so the
    product and the evaluation share cached replies."""
    from app.config import get_settings

    monkeypatch.setenv("GEMINI_API_KEY", KEY)
    monkeypatch.setenv("ANSWER_MODEL", "gemini-test")
    monkeypatch.setenv("ANSWER_SCHEMA_FIELD", "responseJsonSchema")
    get_settings.cache_clear()
    try:
        cache = AnswerCache(tmp_path / "rerank.sqlite")
        model, raw = gemini_rerank_model(get_settings(), cache, budget=DailyBudget(None, 10))
        assert raw.max_attempts == PRODUCT_RERANK_ATTEMPTS == 1
        assert model.settings == (
            "temperature=0.0;max_output_tokens=256;schema_field=responseJsonSchema"
        )
        assert model.schema_version == "rerank-v1"
        cache.close()
    finally:
        get_settings.cache_clear()
