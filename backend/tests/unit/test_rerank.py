"""Rerank (D-030b c2): prompt, bad-output handling, fallback and cache key.
Fake models only: no network, no database."""

import ast
import json
from pathlib import Path

import pytest
from gen_fixtures import make_chunk

from app.generation.cache import AnswerCache, CachedAnswerModel, cache_key
from app.generation.model import FakeAnswerModel, ModelError, ModelUnavailable
from app.generation.output import SCHEMA_VERSION
from app.retrieval import rerank as rr
from app.retrieval.rerank import (
    RERANK_SCHEMA_VERSION,
    apply_ranking,
    build_rerank_prompt,
    parse_ranking,
    rerank,
)

QUESTION = "Why did the engine lose power?"
POOL = [make_chunk(i, f"Passage number {i} about the flight.") for i in range(1, 16)]


def ids(chunks: list) -> list[int]:  # type: ignore[type-arg]
    return [c.rank for c in chunks]


def ranking(*labels: object) -> str:
    return json.dumps({"ranking": list(labels)})


def test_the_prompt_holds_only_the_question_and_chunk_fields() -> None:
    p = build_rerank_prompt(QUESTION, POOL)
    assert list(p.labels) == [f"C{i}" for i in range(1, 16)]
    assert p.labels["C3"] is POOL[2]
    assert QUESTION in p.user and all(c.text in p.user for c in POOL)
    # Same question and chunks -> the same prompt (the cache works); other text -> other.
    assert build_rerank_prompt(QUESTION, POOL).user == p.user
    stripped = p.user.replace(QUESTION, "")
    for c in POOL:
        stripped = stripped.replace(c.text, "")
    # What is left is labels, delimiters, report and section headers: no other data.
    allowed = {"Passages:", "Question:", "Return", "the", "JSON", "object.", "Report:", "Section:",
               "ANC21LA073", "Analysis", "|"}  # fmt: skip
    for line in stripped.splitlines():
        words = line.replace("<<<", " ").replace(">>>", " ").split()
        for w in words:
            assert w in allowed or w.startswith(("PASSAGE", "END", "C")) or len(w) == 12, w


def test_the_rerank_module_imports_nothing_from_evaluation() -> None:
    tree = ast.parse(Path(rr.__file__).read_text(encoding="utf-8"))
    names = [a.name for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names]
    names += [n.module or "" for n in ast.walk(tree) if isinstance(n, ast.ImportFrom)]
    assert names and not [n for n in names if n.startswith("app.evaluation")]


def test_picks_first_then_vector_order_fills_to_ten() -> None:
    p = build_rerank_prompt(QUESTION, POOL)
    assert ids(apply_ranking(p, ["C12", "C3"])) == [12, 3, 1, 2, 4, 5, 6, 7, 8, 9]
    assert ids(apply_ranking(p, [])) == list(range(1, 11))


def test_bad_labels_are_ignored_and_counted() -> None:
    labels = [f"C{i}" for i in range(1, 16)]
    r = parse_ranking(ranking("C5", "C99", "C5", 7, " C2 ", "S1"), labels)
    assert r.picked == ("C5", "C2") and r.unknown == 3 and r.repeated == 1 and r.extra == 0
    many = parse_ranking(ranking(*labels), labels)
    assert len(many.picked) == 10 and many.extra == 5


@pytest.mark.parametrize("text", ["not json", "[]", '{"order": ["C1"]}', '{"ranking": "C1"}'])
def test_a_reply_that_does_not_parse_falls_back_to_the_vector_order(text: str) -> None:
    o = rerank(FakeAnswerModel(text), QUESTION, POOL)
    assert o.fallback == "bad_output" and ids(o.chunks) == list(range(1, 11))
    assert o.ranking is None and o.reply is not None


def test_a_good_reply_reorders() -> None:
    o = rerank(FakeAnswerModel(ranking("C15", "C1", "C9")), QUESTION, POOL)
    assert o.fallback is None and ids(o.chunks) == [15, 1, 9, 2, 3, 4, 5, 6, 7, 8]
    assert o.latency_ms is not None and o.ranking is not None and o.ranking.picked[0] == "C15"


def test_a_failed_call_falls_back_in_the_product() -> None:
    down = rerank(FakeAnswerModel(ModelUnavailable("429")), QUESTION, POOL)
    assert down.fallback == "unavailable" and ids(down.chunks) == list(range(1, 11))
    bad = rerank(FakeAnswerModel(ModelError("HTTP 400")), QUESTION, POOL)
    assert bad.fallback == "model_error" and ids(bad.chunks) == list(range(1, 11))


def test_the_evaluation_stops_instead_of_counting_a_cap_or_quota_stop() -> None:
    with pytest.raises(ModelUnavailable):
        rerank(FakeAnswerModel(ModelUnavailable("cap")), QUESTION, POOL, stop_on_unavailable=True)


def test_an_empty_pool_makes_no_call_and_a_small_pool_never_loses_chunks() -> None:
    fake = FakeAnswerModel(ranking("C1"))
    assert rerank(fake, QUESTION, []).chunks == [] and fake.calls == []
    o = rerank(FakeAnswerModel(ranking("C3")), QUESTION, POOL[:4])
    assert ids(o.chunks) == [3, 1, 2, 4]


def test_the_cache_key_has_its_own_schema_version_and_answer_keys_do_not_change(
    tmp_path: Path,
) -> None:
    old_style = cache_key("m", "s", "sys", "user")
    assert old_style == cache_key("m", "s", "sys", "user", SCHEMA_VERSION)
    assert cache_key("m", "s", "sys", "user", RERANK_SCHEMA_VERSION) != old_style
    cache = AnswerCache(tmp_path / "rerank.sqlite")
    fake = FakeAnswerModel(ranking("C2"))
    model = CachedAnswerModel(fake, cache, "s", RERANK_SCHEMA_VERSION)
    first = rerank(model, QUESTION, POOL)
    again = rerank(model, QUESTION, POOL)
    assert len(fake.calls) == 1 and again.reply is not None and again.reply.cached
    assert ids(first.chunks) == ids(again.chunks)
    rerank(model, QUESTION, POOL[1:])  # another pool -> another prompt -> a new call
    assert len(fake.calls) == 2
