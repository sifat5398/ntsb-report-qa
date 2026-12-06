"""Reciprocal Rank Fusion (RRF): merge ranked lists using ranks only.

score(item) = sum over the lists that contain it of 1 / (k + rank), rank from 1.

Why ranks only: vector search gives cosine similarity, keyword search gives a
different score on a different scale. RRF ignores both scales. k = 60 is the
constant from the original paper (Cormack et al., 2009); we do not tune it.
RRF scores are NOT calibrated (0.03 means nothing on its own), so the Phase 5
"I don't know" check uses cosine similarity, not this score (D-022).
"""

from __future__ import annotations

from collections.abc import Hashable, Sequence

RRF_K = 60


def rrf[T: Hashable](rankings: Sequence[Sequence[T]], k: int = RRF_K) -> list[tuple[T, float]]:
    """Fuse ranked lists (best first) into one list of (item, score), best first.

    Ties are broken deterministically: by the item's rank in the first list,
    then in the second list, and so on (missing = worst), then by str(item).
    An item repeated inside one list counts only at its first (best) rank.
    """
    if k < 1:
        raise ValueError("k must be at least 1")
    best_ranks: list[dict[T, int]] = []
    for ranking in rankings:
        ranks: dict[T, int] = {}
        for position, item in enumerate(ranking, 1):
            ranks.setdefault(item, position)
        best_ranks.append(ranks)

    scores: dict[T, float] = {}
    for ranks in best_ranks:
        for item, rank in ranks.items():
            scores[item] = scores.get(item, 0.0) + 1.0 / (k + rank)

    missing = float("inf")

    def order(item: T) -> tuple[float, tuple[float, ...], str]:
        return (-scores[item], tuple(r.get(item, missing) for r in best_ranks), str(item))

    return [(item, scores[item]) for item in sorted(scores, key=order)]
