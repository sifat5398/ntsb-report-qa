"""Reciprocal Rank Fusion on hand-made rank lists."""

import pytest

from app.retrieval.fusion import RRF_K, rrf


def test_scores_are_exact_sums_of_one_over_k_plus_rank() -> None:
    fused = dict(rrf([["a", "b", "c"], ["c", "a"]]))
    assert fused["a"] == pytest.approx(1 / 61 + 1 / 62)
    assert fused["b"] == pytest.approx(1 / 62)
    assert fused["c"] == pytest.approx(1 / 63 + 1 / 61)
    assert RRF_K == 60


def test_item_in_both_lists_beats_item_in_one() -> None:
    order = [item for item, _ in rrf([["a", "b"], ["b", "z"]])]
    assert order[0] == "b"


def test_item_found_by_only_one_list_is_kept() -> None:
    order = [item for item, _ in rrf([["a"], ["k"]])]
    assert set(order) == {"a", "k"}


def test_empty_lists() -> None:
    assert rrf([]) == []
    assert rrf([[], []]) == []
    # Hybrid equals vector when keyword search finds nothing.
    assert [i for i, _ in rrf([["a", "b"], []])] == ["a", "b"]


def test_ties_break_by_first_list_rank_then_by_item() -> None:
    # "a" and "x" both sit at rank 1 of one list: equal scores.
    assert [i for i, _ in rrf([["a"], ["x"]])] == ["a", "x"]  # first list wins the tie
    assert [i for i, _ in rrf([["x"], ["a"]])] == ["x", "a"]
    # "b" and "a" both score 1/61 + 1/62; "b" is first in the first list (vector).
    assert [i for i, _ in rrf([["b", "a"], ["a", "b"]])] == ["b", "a"]


def test_order_is_deterministic_across_calls() -> None:
    lists = [[f"v{i}" for i in range(50)], [f"v{i}" for i in range(49, -1, -1)]]
    assert rrf(lists) == rrf(lists)


def test_duplicate_inside_one_list_counts_once_at_best_rank() -> None:
    assert dict(rrf([["a", "a"]]))["a"] == pytest.approx(1 / 61)


def test_k_must_be_positive() -> None:
    with pytest.raises(ValueError):
        rrf([["a"]], k=0)
