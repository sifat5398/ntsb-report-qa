"""recall@k, self-exclusion, near-ties, the pass rule and the questions file (D-024)."""

from pathlib import Path
from uuid import UUID, uuid4

import pytest

from app.retrieval.ann_check import (
    Comparison,
    compare,
    plan_matches,
    read_questions,
    summarize,
    verdict,
)
from app.retrieval.vector import (
    PLANNER_SWITCHES,
    VectorHit,
    ef_search_for,
    session_settings,
)

IDS = [uuid4() for _ in range(12)]


def hits(ids: list[UUID], sims: list[float] | None = None) -> list[VectorHit]:
    sims = sims or [1.0 - i * 0.01 for i in range(len(ids))]
    return [VectorHit(c, r, s) for r, (c, s) in enumerate(zip(ids, sims, strict=True), 1)]


def test_identical_lists_have_recall_one() -> None:
    assert compare(hits(IDS[:10]), hits(IDS[:10]), 10) == Comparison(1.0, 0, 0)


def test_order_inside_the_top_k_does_not_matter() -> None:
    assert compare(hits(IDS[:10]), hits(list(reversed(IDS[:10]))), 10).recall == 1.0


def test_one_miss_out_of_ten() -> None:
    exact = hits(IDS[:10])
    hnsw = hits(IDS[:9] + [IDS[11]])  # rank 10 replaced by a chunk exact did not return
    result = compare(exact, hnsw, 10)
    assert result.recall == pytest.approx(0.9)
    assert result.misses == 1


def test_a_miss_at_the_edge_is_a_near_tie_and_a_deep_miss_is_not() -> None:
    sims = [0.90, 0.80, 0.70, 0.6005, 0.60]
    exact = hits(IDS[:5], sims)
    edge_miss = compare(exact, hits(IDS[:3] + [IDS[4], IDS[9]]), 5)  # misses 0.6005
    deep_miss = compare(exact, hits([IDS[0]] + IDS[2:5] + [IDS[9]]), 5)  # misses 0.80
    assert (edge_miss.misses, edge_miss.near_ties) == (1, 1)
    assert (deep_miss.misses, deep_miss.near_ties) == (1, 0)


def test_the_query_chunk_is_left_out_of_both_lists() -> None:
    me = IDS[0]
    exact = hits(IDS[:11])  # k + 1 rows, the query chunk first
    hnsw = hits([me] + IDS[1:10] + [IDS[11]])  # finds itself, misses IDS[10]
    assert compare(exact, hnsw, 10, exclude=me) == Comparison(0.9, 1, 1)
    # Without exclusion the query's own chunk would count as a free hit.
    assert compare(exact, hnsw, 10).recall == 1.0


def test_fewer_exact_rows_than_k_is_an_error() -> None:
    with pytest.raises(ValueError, match="fewer than k=10"):
        compare(hits(IDS[:5]), hits(IDS[:5]), 10)


def test_summary_counts() -> None:
    s = summarize(10, [Comparison(1.0, 0, 0), Comparison(0.9, 1, 1), Comparison(0.8, 2, 0)])
    assert (s.queries, s.min, s.below_one, s.misses, s.near_ties) == (3, 0.8, 2, 3, 1)
    assert s.mean == pytest.approx(0.9)


PERFECT = Comparison(1.0, 0, 0)


def test_pass_rule_passes_when_everything_is_found() -> None:
    assert verdict([summarize(10, [PERFECT] * 30), summarize(50, [PERFECT] * 30)]) == (
        True,
        [],
    )


def test_pass_rule_k10_mean_and_min() -> None:
    # 2 misses in 30 queries of k=10: mean 0.9933 passes; one query at 0.8 fails the min.
    two_spread = [Comparison(0.9, 1, 0)] * 2 + [PERFECT] * 28
    two_in_one = [Comparison(0.8, 2, 0)] + [PERFECT] * 29
    k50 = summarize(50, [PERFECT] * 30)
    assert verdict([summarize(10, two_spread), k50])[0]
    passed, reasons = verdict([summarize(10, two_in_one), k50])
    assert not passed
    assert reasons == ["k=10: min recall 0.8000 < 0.9"]


def test_pass_rule_k10_mean_below_099_fails() -> None:
    four = [Comparison(0.9, 1, 0)] * 4 + [PERFECT] * 26  # mean 0.9867, each query >= 0.9
    passed, reasons = verdict([summarize(10, four), summarize(50, [PERFECT] * 30)])
    assert not passed
    assert reasons == ["k=10: mean recall 0.9867 < 0.99"]


def test_pass_rule_k50_has_no_per_query_minimum() -> None:
    k10 = summarize(10, [PERFECT] * 30)
    one_bad = [Comparison(0.5, 25, 0)] + [PERFECT] * 29  # mean 0.983 passes
    low_mean = [Comparison(0.9, 5, 0)] * 5 + [PERFECT] * 25  # mean 0.9833 passes
    lower = [Comparison(0.9, 5, 0)] * 7 + [PERFECT] * 23  # mean 0.9767 fails
    assert verdict([k10, summarize(50, one_bad)])[0]
    assert verdict([k10, summarize(50, low_mean)])[0]
    passed, reasons = verdict([k10, summarize(50, lower)])
    assert not passed
    assert reasons == ["k=50: mean recall 0.9767 < 0.98"]


def test_pass_rule_fails_when_a_k_was_not_measured() -> None:
    passed, reasons = verdict([summarize(10, [PERFECT] * 30)])
    assert not passed
    assert reasons == ["k=50: not measured"]


HNSW_PLAN = """Limit  (cost=...)
  ->  Index Scan using chunks_embedding_hnsw_small on chunks  (cost=...)
        Order By: (embedding <=> '[...]'::vector)"""
EXACT_PLAN = """Limit  (cost=...)
  ->  Sort  (cost=...)
        ->  Seq Scan on chunks  (cost=...)"""


def test_plan_checks() -> None:
    assert plan_matches(HNSW_PLAN, "small", "hnsw")
    assert not plan_matches(HNSW_PLAN, "large", "hnsw")  # the other preset's index
    assert not plan_matches(EXACT_PLAN, "small", "hnsw")
    assert plan_matches(EXACT_PLAN, "small", "exact")
    assert not plan_matches(HNSW_PLAN, "small", "exact")
    bitmap = EXACT_PLAN.replace("Seq Scan on chunks", "Bitmap Index Scan on chunks_pkey")
    assert not plan_matches(bitmap, "small", "exact")  # any index use fails "exact"


def test_ef_search_can_only_widen_the_walk() -> None:
    assert ef_search_for(10) == 40
    assert ef_search_for(50) == 50
    assert ef_search_for(10, 100) == 100
    assert ef_search_for(50, 20) == 50  # never narrower than the limit
    assert "100" in session_settings("hnsw", 10, 100)[0].as_string(None)
    assert len(session_settings("exact", 10, 100)) == 1  # exact ignores ef_search


def write(tmp_path: Path, text: str) -> Path:
    path = tmp_path / "questions.csv"
    path.write_text(text, encoding="utf-8")
    return path


def test_read_questions(tmp_path: Path) -> None:
    path = write(
        tmp_path,
        'question,expected\n"Why, exactly, did it crash?",ANC21LA073\n'
        "Which midairs?,CEN23FA333;LAX08FA265\nBanana bread?,\n",
    )
    questions = read_questions(path)
    assert [q.text for q in questions] == [
        "Why, exactly, did it crash?",
        "Which midairs?",
        "Banana bread?",
    ]
    assert [q.expected for q in questions] == [
        ("ANC21LA073",),
        ("CEN23FA333", "LAX08FA265"),
        (),
    ]


@pytest.mark.parametrize(
    ("text", "error"),
    [
        ("q,expected\nA?,ANC21LA073\n", "header"),
        ("question,expected\n ,ANC21LA073\n", "empty question"),
        ("question,expected\nA?,N97HA\n", "not an accident number"),
        ("question,expected\nA?,\nA?,\n", "duplicate"),
    ],
)
def test_read_questions_rejects_bad_files(tmp_path: Path, text: str, error: str) -> None:
    with pytest.raises(ValueError, match=error):
        read_questions(write(tmp_path, text))


def test_auto_sets_no_planner_switch() -> None:
    for index in ("auto", "hnsw", "exact"):
        statements = " ".join(s.as_string(None) for s in session_settings(index, 10))
        used = {name for name in PLANNER_SWITCHES if name in statements}
        assert (
            used
            == {
                "auto": set(),
                "hnsw": {"enable_seqscan", "enable_sort"},
                "exact": {"enable_indexscan"},
            }[index]
        )


def test_auto_has_no_required_plan() -> None:
    with pytest.raises(ValueError, match="auto"):
        plan_matches(HNSW_PLAN, "small", "auto")
