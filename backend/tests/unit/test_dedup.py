"""Near-duplicate collapse rule (D-027, D-029)."""

import pytest

from app.retrieval.dedup import DUPLICATE_JACCARD, collapse, jaccard, shingles

LONG = "The pilot reported that the engine lost power shortly after takeoff from runway 27."


def test_shingles_use_the_prompt_view() -> None:
    # Line breaks and case do not matter; a line-end hyphen joins like reflow() does.
    assert shingles("The twin-\nengine AIRPLANE climbed out") == shingles(
        "the twin-engine airplane climbed out"
    )


def test_short_and_empty_texts() -> None:
    assert shingles("") == frozenset()
    assert shingles("Probable Cause") == frozenset([("probable", "cause")])
    assert jaccard(frozenset(), frozenset()) == 0.0


def test_jaccard_values() -> None:
    a = shingles(LONG)
    assert jaccard(a, a) == 1.0
    other = shingles("Completely different words about weather and visibility today.")
    assert jaccard(a, other) == 0


def items(*pairs: tuple[str, str]) -> list[tuple[int, str, str]]:
    return [(i, doc, text) for i, (doc, text) in enumerate(pairs)]


def run(ranked: list[tuple[int, str, str]], k: int) -> tuple[list[int], list[int]]:
    kept, skipped = collapse(ranked, k, document_of=lambda t: t[1], text_of=lambda t: t[2])
    return [t[0] for t in kept], [t[0] for t in skipped]


def test_same_document_repeat_is_skipped_and_the_next_fills_k() -> None:
    ranked = items(("A", LONG), ("A", LONG.upper()), ("A", "Weather was clear."), ("A", "x y"))
    assert run(ranked, 3) == ([0, 2, 3], [1])


def test_identical_text_in_another_document_is_kept() -> None:
    assert run(items(("A", LONG), ("B", LONG)), 2) == ([0, 1], [])


def test_order_is_kept_and_nothing_past_k_is_examined() -> None:
    ranked = items(("A", "one two three"), ("B", LONG), ("A", "four five six"), ("A", LONG))
    assert run(ranked, 2) == ([0, 1], [])


@pytest.mark.parametrize(("overlap", "dropped"), [(True, True), (False, False)])
def test_threshold_edge(overlap: bool, dropped: bool) -> None:
    words = [f"w{i}" for i in range(40)]
    a = " ".join(words)
    # Replacing the second half: shared shingles fall well below 0.5.
    half = words[:20] + [f"z{i}" for i in range(20)]
    b = " ".join(words) + " extra" if overlap else " ".join(half)
    assert (jaccard(shingles(a), shingles(b)) >= DUPLICATE_JACCARD) is dropped
    assert (run(items(("A", a), ("A", b)), 2)[1] == [1]) is dropped
