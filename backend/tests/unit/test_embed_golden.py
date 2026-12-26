"""Golden questions are embedded as RETRIEVAL_QUERY, through the cache key retrieval
uses, within the cap; settings may only be chosen on dev (D-030). No network."""

import json
from collections.abc import Sequence
from pathlib import Path

import httpx
import pytest

from app.embedding.base import Embedder, RequestBudgetExceeded, TaskType, Vector
from app.embedding.budget import DailyBudget
from app.embedding.cache import CachedEmbedder, EmbeddingCache, text_hash
from app.embedding.fake import FakeEmbedder
from app.embedding.gemini import GeminiEmbedder
from app.embedding.ratelimit import RateLimiter
from app.evaluation.embed_golden import (
    count_cached,
    default_cap,
    embed_all,
    unique_new_texts,
)
from app.evaluation.golden import (
    DEV_PATH,
    TEST_SHA256,
    GoldenFormatError,
    GoldenQuestion,
    TestSetChanged,
    dumps,
    file_sha256,
    final_questions,
    tuning_questions,
)

ROOT = Path(__file__).resolve().parents[3]


def q(qid: str, split: str = "dev", text: str | None = None) -> GoldenQuestion:
    return GoldenQuestion(
        id=qid,
        split=split,  # type: ignore[arg-type]
        type="off_topic",
        question=text or f"Question {qid}?",
        author="claude",
        checked_by="test reviewer",
    )


class MustNotBeCalled:
    model, dimensions = "fake-embedding", 768

    def embed_raw(self, texts: Sequence[str], task_type: TaskType) -> list[Vector]:
        raise AssertionError(f"sent {len(texts)} text(s) as {task_type}")


@pytest.fixture
def cache(tmp_path: Path) -> EmbeddingCache:
    return EmbeddingCache(tmp_path / "cache.sqlite")


QUESTIONS = [q("G001"), q("G002"), q("G003", "test"), q("G004", "test")]


def test_golden_questions_are_embedded_as_retrieval_query(cache: EmbeddingCache) -> None:
    fake = FakeEmbedder()
    embed_all(QUESTIONS, Embedder(CachedEmbedder(fake, cache)))
    assert fake.task_types == ["RETRIEVAL_QUERY"] * len(QUESTIONS)
    assert "RETRIEVAL_DOCUMENT" not in fake.task_types
    rows = cache.conn.execute("SELECT task_type, text_sha256 FROM embeddings").fetchall()
    assert {r[0] for r in rows} == {"RETRIEVAL_QUERY"}
    assert {r[1] for r in rows} == {text_hash(x.question) for x in QUESTIONS}


def test_retrieval_later_finds_every_vector_without_a_call(cache: EmbeddingCache) -> None:
    embed_all(QUESTIONS, Embedder(CachedEmbedder(FakeEmbedder(), cache)))
    later = CachedEmbedder(MustNotBeCalled(), cache)
    for x in QUESTIONS:
        Embedder(later).embed_query(x.question)  # what retrieve() calls
    assert (later.hits, later.misses) == (len(QUESTIONS), 0)


def test_counting_reads_the_cache_only(cache: EmbeddingCache) -> None:
    CachedEmbedder(FakeEmbedder(), cache).embed_raw(["Question G001?"], "RETRIEVAL_QUERY")
    CachedEmbedder(FakeEmbedder(), cache).embed_raw(["Question G003?"], "RETRIEVAL_DOCUMENT")
    rows = count_cached(QUESTIONS, cache, "fake-embedding", 768)
    # G003 is cached only as a DOCUMENT vector: that does not count for a query.
    assert [(r.split, r.questions, r.cached, r.new) for r in rows] == [
        ("dev", 2, 1, 1),
        ("test", 2, 0, 2),
    ]
    assert unique_new_texts(QUESTIONS, cache, "fake-embedding", 768) == 3


def test_cap_is_new_texts_plus_three_retry_slack() -> None:
    assert (default_cap(60), default_cap(1), default_cap(0)) == (63, 4, 0)


def ok(request: httpx.Request) -> httpx.Response:
    n = len(json.loads(request.content)["requests"])
    return httpx.Response(200, json={"embeddings": [{"values": [3.0, 4.0]}] * n})


def test_the_cap_stops_and_keeps_what_was_received(cache: EmbeddingCache) -> None:
    five = [q(f"G00{i}") for i in range(1, 6)]
    gemini = GeminiEmbedder(
        "test-key-NOT-REAL",
        budget=DailyBudget(None),
        dimensions=2,
        max_requests_per_run=3,
        client=httpx.Client(transport=httpx.MockTransport(ok)),
        limiter=RateLimiter(10**6, 10**9, sleep=lambda s: None),
    )
    with pytest.raises(RequestBudgetExceeded):
        embed_all(five, Embedder(CachedEmbedder(gemini, cache)))
    assert (gemini.requests_sent, gemini.texts_sent) == (3, 3)
    assert [r.cached for r in count_cached(five, cache, gemini.model, 2)] == [3, 0]


# ---------------------------------------------------------------- who reads which split


def test_tuning_reads_dev_only() -> None:
    assert {x.split for x in tuning_questions()} == {"dev"}


@pytest.mark.held_out
def test_no_question_is_in_both_splits() -> None:
    dev_ids = {x.id for x in tuning_questions()}
    assert dev_ids and not dev_ids & {x.id for x in final_questions()}


def test_tuning_refuses_a_file_with_test_questions(tmp_path: Path) -> None:
    path = tmp_path / "dev.jsonl"
    path.write_text(dumps([q("G001"), q("G002", "test")]), encoding="utf-8")
    with pytest.raises(GoldenFormatError, match="refused for tuning"):
        tuning_questions(path)


def test_the_test_split_opens_only_if_frozen(tmp_path: Path) -> None:
    path = tmp_path / "test.jsonl"
    path.write_text(dumps([q("G001", "test")]), encoding="utf-8")
    assert [x.id for x in final_questions(path, file_sha256(path))] == ["G001"]
    with pytest.raises(TestSetChanged, match="D-030"):
        final_questions(path)


@pytest.mark.held_out
def test_the_committed_test_split_is_the_frozen_one() -> None:
    assert len(final_questions()) == 35


def test_the_frozen_hash_is_the_one_recorded_in_d030() -> None:
    # The file itself is hashed in test_held_out.py.
    decisions = (ROOT / "DECISIONS.md").read_text(encoding="utf-8")
    assert f"**2026-12-10, current hash:** `{TEST_SHA256}`" in decisions
    assert DEV_PATH.exists()
