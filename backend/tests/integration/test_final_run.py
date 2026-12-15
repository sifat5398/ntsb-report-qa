"""Day 4 steps against a REAL Postgres with fakes (no network): the rerank step, then
the answer step through the product's answer() reading the rerank cache only. Checks
the plumbing (3 repeats, own cache entries, exact new-call counts, stops), not quality."""

import json
from collections.abc import Iterator
from pathlib import Path

import psycopg
import pytest
from corpus import chunks_of
from gen_fixtures import label_of, reply

from app.embedding.base import Embedder
from app.embedding.cache import CachedEmbedder, EmbeddingCache
from app.embedding.fake import FakeEmbedder
from app.evaluation import final_eval as fe
from app.evaluation.golden import Evidence, GoldenQuestion
from app.evaluation.rerank_eval import CacheOnly, RerankCacheMiss
from app.evaluation.retrieval_eval import OfflineOnly
from app.generation.cache import AnswerCache, CachedAnswerModel
from app.generation.model import FakeAnswerModel, ModelUnavailable
from app.generation.output import SCHEMA_VERSION
from app.ingestion.store import Conn, NewDocument, embed_pending, save_document
from app.retrieval.rerank import RERANK_SCHEMA_VERSION

pytestmark = pytest.mark.integration

TARGET = "Registration N97HA. The airplane accumulated ice during the descent."
OTHERS = [f"Paragraph {i}: the flight continued in clear weather." for i in range(30)]
QUESTION = "How did ice affect N97HA?"
OFF = "What is the capital of France?"
QUOTE = "The airplane accumulated ice during the descent."
FAKE_ID = FakeAnswerModel("").model_id  # the cache-only reader must use the same model id


@pytest.fixture
def conn(migrated_db: str) -> Iterator[Conn]:
    with psycopg.connect(migrated_db, autocommit=True) as c:
        doc = NewDocument(title="ANC21LA073", content_hash="h-1", page_count=1,
                          accident_number="ANC21LA073")  # fmt: skip
        save_document(c, doc, {cfg: chunks_of([*OTHERS, TARGET], "Analysis")
                               for cfg in ("small", "large")})  # fmt: skip
        embed_pending(c, Embedder(FakeEmbedder()), "with_context")
        yield c


def questions() -> list[GoldenQuestion]:
    single = GoldenQuestion(
        "T001", "test", "single", QUESTION, expected_reports=("ANC21LA073",),
        evidence=(Evidence("ANC21LA073", TARGET),), expected_facts=("Ice built up.",),
        author="claude", checked_by="t",
    )  # fmt: skip
    return [single, GoldenQuestion("T002", "test", "off_topic", OFF, author="c", checked_by="t")]


def offline(tmp_path: Path) -> Embedder:
    cache = EmbeddingCache(tmp_path / "emb.sqlite")
    CachedEmbedder(FakeEmbedder(), cache).embed_raw([QUESTION, OFF], "RETRIEVAL_QUERY")
    return Embedder(CachedEmbedder(OfflineOnly("fake-embedding", 768), cache))


def target_first(system: str, prompt: str) -> str:
    for block in prompt.split("<<<PASSAGE ")[1:]:
        if TARGET in block:
            return json.dumps({"ranking": [block.split()[0]]})
    return json.dumps({"ranking": []})


def answers(system: str, prompt: str) -> str:
    if QUOTE not in prompt:
        return reply(answerable=False)
    return reply(("Ice built up.", [(label_of(prompt, QUOTE), QUOTE)]))


def models(inner: object, cache: AnswerCache, version: str) -> dict[int, CachedAnswerModel]:
    return {r: CachedAnswerModel(inner, cache, "s", version, fe.salt(r))  # type: ignore[arg-type]
            for r in (1, 2, 3)}  # fmt: skip


def test_rerank_then_answer_through_the_product(conn: Conn, tmp_path: Path) -> None:
    emb, qs = offline(tmp_path), questions()
    rr_cache, ans_cache = AnswerCache(tmp_path / "rr.sqlite"), AnswerCache(tmp_path / "a.sqlite")
    reranker = FakeAnswerModel(target_first)
    rr_models = models(reranker, rr_cache, RERANK_SCHEMA_VERSION)
    plan = fe.plan_rerank(conn, emb, qs, rr_cache, rr_models)
    assert [(p.repeat, p.question.id, p.needs_call) for p in plan] == [
        (1, "T001", True), (1, "T002", True), (2, "T001", True), (2, "T002", True),
        (3, "T001", True), (3, "T002", True),
    ]  # fmt: skip
    assert all(p.pool_first10_is_k10 for p in plan)
    rows = fe.run_rerank(plan, rr_models, sleep=lambda s: None)
    assert len(reranker.calls) == 6  # one real call per repeat: own cache entries
    assert all(r["fallback"] is None for r in rows)

    # The answer step reads the rerank cache only.
    cached_rr = models(CacheOnly(FAKE_ID), rr_cache, RERANK_SCHEMA_VERSION)
    answerer = FakeAnswerModel(answers)
    ans_models = models(answerer, ans_cache, SCHEMA_VERSION)
    aplan = fe.plan_answers(conn, emb, qs, cached_rr, ans_cache, ans_models)
    assert sum(p.needs_call for p in aplan) == 6
    out = fe.run_answers(conn, emb, aplan, cached_rr, ans_models, min_similarity=None,
                         sleep=lambda s: None)  # fmt: skip
    assert len(answerer.calls) == 6
    single = [r for r in out if r["id"] == "T001"]
    assert [r["repeat"] for r in single] == [1, 2, 3] and {r["arm"] for r in single} == {
        "r1", "r2", "r3"
    }  # fmt: skip
    assert all(not r["refused"] and r["retrieval_finds"] for r in single)
    assert all(r["rerank"]["applied"] and r["rerank"]["fallback"] is None for r in out)
    assert all(r["chunks"][0] == rows[0]["reranked_ids"][0] for r in single)
    # A second plan finds everything cached: a resume pays nothing twice.
    again = fe.plan_answers(conn, emb, qs, cached_rr, ans_cache, ans_models)
    assert sum(p.needs_call for p in again) == 0


def test_the_answer_step_stops_on_a_missing_rerank_reply(conn: Conn, tmp_path: Path) -> None:
    emb, qs = offline(tmp_path), questions()
    empty = AnswerCache(tmp_path / "rr.sqlite")
    ans_cache = AnswerCache(tmp_path / "a.sqlite")
    answerer = FakeAnswerModel(answers)
    with pytest.raises(RerankCacheMiss):
        fe.plan_answers(conn, emb, qs, models(CacheOnly(FAKE_ID), empty, RERANK_SCHEMA_VERSION),
                        ans_cache, models(answerer, ans_cache, SCHEMA_VERSION))  # fmt: skip
    plan = [fe.PlannedAnswer(1, qs[0], True)]
    reader = models(CacheOnly(FAKE_ID), empty, RERANK_SCHEMA_VERSION)
    with pytest.raises(RerankCacheMiss):
        fe.run_answers(conn, emb, plan, reader, models(answerer, ans_cache, SCHEMA_VERSION),
                       min_similarity=None)  # fmt: skip
    assert answerer.calls == []  # no answer call without its reranked top 10


def test_the_rerank_step_stops_instead_of_falling_back(conn: Conn, tmp_path: Path) -> None:
    emb, qs = offline(tmp_path), questions()
    cache = AnswerCache(tmp_path / "rr.sqlite")
    down = models(FakeAnswerModel(ModelUnavailable("HTTP 503")), cache, RERANK_SCHEMA_VERSION)
    plan = fe.plan_rerank(conn, emb, qs, cache, down)
    done: list[object] = []
    with pytest.raises(ModelUnavailable):
        fe.run_rerank(plan, down, sleep=lambda s: None, on_record=done.append)
    assert done == []  # nothing recorded as a fallback
