"""(c2) stage 1 plan and run against a REAL Postgres (D-030b). FakeEmbedder vectors
from a disk cache (OfflineOnly) and a fake rerank model: this checks the plumbing
(pool, baseline, exact new-call counts, cache, stop on the cap), not quality."""

import json
from collections.abc import Iterator
from pathlib import Path

import psycopg
import pytest
from corpus import chunks_of

from app.embedding.base import Embedder
from app.embedding.cache import CachedEmbedder, EmbeddingCache
from app.embedding.fake import FakeEmbedder
from app.evaluation.golden import Evidence, GoldenQuestion
from app.evaluation.rerank_eval import plan_rerank, rerank_cap, run_rerank
from app.evaluation.retrieval_eval import OfflineOnly
from app.generation.cache import AnswerCache, CachedAnswerModel
from app.generation.model import FakeAnswerModel, ModelUnavailable
from app.ingestion.store import Conn, NewDocument, embed_pending, save_document
from app.retrieval.rerank import RERANK_SCHEMA_VERSION

pytestmark = pytest.mark.integration

TARGET = "Registration N97HA. The airplane accumulated ice during the descent."
OTHERS = [f"Paragraph {i}: the flight continued in clear weather." for i in range(30)]
QUESTION = "How did ice affect N97HA?"
OFF = "What is the capital of France?"


@pytest.fixture
def conn(migrated_db: str) -> Iterator[Conn]:
    with psycopg.connect(migrated_db, autocommit=True) as c:
        doc = NewDocument(title="ANC21LA073", content_hash="h-1", page_count=1,
                          accident_number="ANC21LA073")  # fmt: skip
        texts = [*OTHERS, TARGET]
        save_document(c, doc, {cfg: chunks_of(texts, "Analysis") for cfg in ("small", "large")})
        embed_pending(c, Embedder(FakeEmbedder()), "with_context")
        yield c


def questions() -> list[GoldenQuestion]:
    single = GoldenQuestion(
        "G002", "dev", "single", QUESTION, expected_reports=("ANC21LA073",),
        evidence=(Evidence("ANC21LA073", TARGET),), expected_facts=("Ice built up.",),
        author="claude", checked_by="t",
    )  # fmt: skip
    off = GoldenQuestion("G047", "dev", "off_topic", OFF, author="claude", checked_by="t")
    return [single, off]


def offline(tmp_path: Path) -> Embedder:
    cache = EmbeddingCache(tmp_path / "emb.sqlite")
    CachedEmbedder(FakeEmbedder(), cache).embed_raw([QUESTION, OFF], "RETRIEVAL_QUERY")
    return Embedder(CachedEmbedder(OfflineOnly("fake-embedding", 768), cache))


def target_label(system: str, prompt: str) -> str:
    """The fake reranker puts the TARGET passage first."""
    for block in prompt.split("<<<PASSAGE ")[1:]:
        if TARGET in block:
            return json.dumps({"ranking": [block.split()[0]]})
    return json.dumps({"ranking": []})


def test_plan_run_and_cache(conn: Conn, tmp_path: Path) -> None:
    cache = AnswerCache(tmp_path / "rerank.sqlite")
    fake = FakeAnswerModel(target_label)
    model = CachedAnswerModel(fake, cache, "s", RERANK_SCHEMA_VERSION)
    emb = offline(tmp_path)
    plan = plan_rerank(conn, emb, {"old35": questions()}, cache, model)
    assert [(p.set, p.needs_call) for p in plan] == [("old35", True), ("old35", True)]
    assert all(len(p.baseline.chunks) == 10 for p in plan)
    assert all(len(p.pool.chunks) == 31 for p in plan)  # small pool: the whole document
    for p in plan:  # the pool's top 10 is the current system's top 10
        assert [c.chunk_id for c in p.pool.chunks[:10]] == [c.chunk_id for c in p.baseline.chunks]
    assert rerank_cap(sum(p.needs_call for p in plan)) == 5
    rows = run_rerank(plan, model, sleep=lambda s: None)
    assert len(fake.calls) == 2
    single = rows[0]
    assert single["reranked"]["finds"] is True and single["picked"] == 1
    assert single["pool_prefix_is_baseline"] is True and single["fallback"] is None
    assert rows[1]["baseline"] == {"recall@10": None, "finds": None}
    again = plan_rerank(conn, emb, {"old35": questions()}, cache, model)
    assert [p.needs_call for p in again] == [False, False]
    run_rerank(again, model, sleep=lambda s: None)
    assert len(fake.calls) == 2  # all from the cache


def test_a_cap_stop_ends_the_run_and_keeps_the_records(conn: Conn, tmp_path: Path) -> None:
    cache = AnswerCache(tmp_path / "rerank.sqlite")
    calls = {"n": 0}

    def first_then_cap(system: str, prompt: str) -> str:
        calls["n"] += 1
        if calls["n"] > 1:
            raise ModelUnavailable("Answer request cap reached (1 per run).")
        return target_label(system, prompt)

    model = CachedAnswerModel(FakeAnswerModel(first_then_cap), cache, "s", RERANK_SCHEMA_VERSION)
    plan = plan_rerank(conn, offline(tmp_path), {"new36": questions()}, cache, model)
    done: list[dict[str, object]] = []
    with pytest.raises(ModelUnavailable):
        run_rerank(plan, model, sleep=lambda s: None, on_record=done.append)
    assert [r["id"] for r in done] == ["G002"] and done[0]["set"] == "new36"
