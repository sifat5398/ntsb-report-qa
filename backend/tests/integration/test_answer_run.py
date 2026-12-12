"""The dev answer run's plan and run against a REAL Postgres (D-030 pre-registration).
FakeEmbedder vectors from a disk cache (OfflineOnly) and a fake answer model: this
checks the plumbing (two arms, exact new-call counts, zero network), not quality."""

from collections.abc import Iterator
from pathlib import Path

import psycopg
import pytest
from corpus import chunks_of
from gen_fixtures import label_of, reply

from app.embedding.base import Embedder, EmbeddingError
from app.embedding.cache import CachedEmbedder, EmbeddingCache
from app.embedding.fake import FakeEmbedder
from app.evaluation.answer_eval import (
    ARMS_6B,
    add_retrieval_finds,
    answer_cap,
    chunk_hits,
    plan_answers,
    run_answers,
)
from app.evaluation.golden import Evidence, GoldenQuestion
from app.evaluation.retrieval_eval import OfflineOnly
from app.generation.cache import AnswerCache, CachedAnswerModel
from app.generation.model import FakeAnswerModel
from app.ingestion.store import Conn, NewDocument, embed_pending, save_document

pytestmark = pytest.mark.integration

TARGET = "Registration N97HA. The airplane accumulated ice during the descent."
OTHERS = [f"Paragraph {i}: the flight continued in clear weather." for i in range(30)]
QUESTION = "How did ice affect N97HA?"
FILLER = "the flight continued in clear weather"


@pytest.fixture
def conn(migrated_db: str) -> Iterator[Conn]:
    with psycopg.connect(migrated_db, autocommit=True) as c:
        doc = NewDocument(title="ANC21LA073", content_hash="h-1", page_count=1,
                          accident_number="ANC21LA073")  # fmt: skip
        texts = [*OTHERS, TARGET]
        save_document(c, doc, {cfg: chunks_of(texts, "Analysis") for cfg in ("small", "large")})
        embed_pending(c, Embedder(FakeEmbedder()), "with_context")
        yield c


def question(text: str = QUESTION) -> GoldenQuestion:
    return GoldenQuestion(
        "G002", "dev", "single", text, expected_reports=("ANC21LA073",),
        evidence=(Evidence("ANC21LA073", TARGET),), expected_facts=("Ice built up.",),
        author="claude", checked_by="t",
    )  # fmt: skip


def offline(tmp_path: Path, *cached: str) -> Embedder:
    cache = EmbeddingCache(tmp_path / "emb.sqlite")
    CachedEmbedder(FakeEmbedder(), cache).embed_raw(list(cached), "RETRIEVAL_QUERY")
    return Embedder(CachedEmbedder(OfflineOnly("fake-embedding", 768), cache))


def test_two_arms_exact_new_calls_then_all_cached(conn: Conn, tmp_path: Path) -> None:
    def good(system: str, prompt: str) -> str:
        # Fake vectors do not rank TARGET first: cite a phrase every filler chunk holds.
        return reply(("The weather was clear.", [(label_of(prompt, FILLER), FILLER)]))

    fake = FakeAnswerModel(good)
    cache = AnswerCache(tmp_path / "answers.sqlite")
    model = CachedAnswerModel(fake, cache)
    emb = offline(tmp_path, QUESTION)
    plan = plan_answers(conn, emb, [question()], cache, model)
    assert [(p.arm, len(p.retrieval.chunks), p.needs_call) for p in plan] == [
        ("k10", 10, True), ("k20", 20, True)]  # fmt: skip
    assert answer_cap(sum(p.needs_call for p in plan)) == 5
    rows = run_answers(plan, model, sleep=lambda s: None)
    assert len(fake.calls) == 2 and fake.calls[0][1] != fake.calls[1][1]  # different prompts
    assert all(not r["refused"] for r in rows) and rows[1]["k"] == 20
    again = plan_answers(conn, emb, [question()], cache, model)
    assert not any(p.needs_call for p in again)  # a rerun sends nothing
    run_answers(again, model, sleep=lambda s: None)
    assert len(fake.calls) == 2 and model.hits == 2


def test_an_uncached_question_vector_stops_the_plan(conn: Conn, tmp_path: Path) -> None:
    cache = AnswerCache(tmp_path / "answers.sqlite")
    model = CachedAnswerModel(FakeAnswerModel("{}"), cache)
    with pytest.raises(EmbeddingError, match="no API calls"):
        plan_answers(conn, offline(tmp_path), [question()], cache, model)


def test_the_6b_plan_has_one_arm_and_records_retrieval_finds(conn: Conn, tmp_path: Path) -> None:
    def good(system: str, prompt: str) -> str:
        return reply(("The weather was clear.", [(label_of(prompt, FILLER), FILLER)]))

    fake = FakeAnswerModel(good)
    cache = AnswerCache(tmp_path / "answers.sqlite")
    model = CachedAnswerModel(fake, cache)
    emb = offline(tmp_path, QUESTION)
    plan = plan_answers(conn, emb, [question()], cache, model, arms=ARMS_6B)
    assert [(p.arm, len(p.retrieval.chunks), p.needs_call) for p in plan] == [("k10", 10, True)]
    rows = run_answers(plan, model, sleep=lambda s: None)
    target_in_top10 = any(TARGET in c.text for c in plan[0].retrieval.chunks)
    assert len(fake.calls) == 1 and rows[0]["retrieval_finds"] is target_in_top10


def test_finds_refilled_from_the_database_match_the_live_value(conn: Conn, tmp_path: Path) -> None:
    def good(system: str, prompt: str) -> str:
        return reply(("The weather was clear.", [(label_of(prompt, FILLER), FILLER)]))

    cache = AnswerCache(tmp_path / "answers.sqlite")
    model = CachedAnswerModel(FakeAnswerModel(good), cache)
    plan = plan_answers(conn, offline(tmp_path, QUESTION), [question()], cache, model,
                        arms=ARMS_6B)  # fmt: skip
    live = run_answers(plan, model, sleep=lambda s: None)[0]
    old = {k: v for k, v in live.items() if k != "retrieval_finds"}
    hits = chunk_hits(conn, old["chunks"])
    assert len(hits) == 10 and all(h.accident_number == "ANC21LA073" for h in hits.values())
    refilled = add_retrieval_finds([old], [question()], hits)[0]
    assert refilled["retrieval_finds"] is live["retrieval_finds"]
