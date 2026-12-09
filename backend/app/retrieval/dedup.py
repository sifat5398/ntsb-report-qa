"""Near-duplicate collapse at retrieval time (DECISIONS.md D-027, D-029).

Older two-aircraft reports hold one full report per aircraft, so most of the
text appears twice in the same PDF (LAX08FA265, DCA12CA021). Without this
step one passage can fill several of the top-k slots.

Rule: walk the ranked list best first; skip a chunk when its Jaccard similarity
with a chunk ALREADY KEPT from the SAME document is >= DUPLICATE_JACCARD; stop
when k chunks are kept. Jaccard = shared word 5-shingles / all word 5-shingles,
over normalize_ws(reflow(text)).lower(), the view the prompt shows.

Why 0.5 (measured 2026-12-09 on all same-document chunk pairs of the corpus,
D-029): pairs at or above 0.5 exist only in LAX08FA265 and DCA12CA021; the
highest pair in any other report is below 0.5. The corpus test pins this.
Chunks from DIFFERENT documents are never collapsed, even when identical
(template boilerplate): they belong to different reports.
"""

from __future__ import annotations

from collections.abc import Callable, Hashable, Sequence

from app.text_utils import normalize_ws, reflow

DUPLICATE_JACCARD = 0.5
SHINGLE_WORDS = 5

Shingles = frozenset[tuple[str, ...]]


def shingles(text: str, n: int = SHINGLE_WORDS) -> Shingles:
    """Word n-grams of the prompt view. A text shorter than n words is one shingle."""
    words = normalize_ws(reflow(text)).lower().split()
    if not words:
        return frozenset()
    if len(words) < n:
        return frozenset([tuple(words)])
    return frozenset(tuple(words[i : i + n]) for i in range(len(words) - n + 1))


def jaccard(a: Shingles, b: Shingles) -> float:
    union = len(a | b)
    return len(a & b) / union if union else 0.0


def collapse[T: Hashable](
    ranked: Sequence[T],
    k: int,
    document_of: Callable[[T], Hashable],
    text_of: Callable[[T], str],
    threshold: float = DUPLICATE_JACCARD,
) -> tuple[list[T], list[T]]:
    """Best-first top-k without same-document near-duplicates.

    Returns (kept, skipped). `skipped` lists the dropped items in the order seen
    (only those met before k were kept), so a caller can log what collapsed.
    """
    kept: list[T] = []
    skipped: list[T] = []
    seen: dict[Hashable, list[Shingles]] = {}
    for item in ranked:
        if len(kept) >= k:
            break
        doc = document_of(item)
        sh = shingles(text_of(item))
        if any(jaccard(sh, other) >= threshold for other in seen.get(doc, [])):
            skipped.append(item)
            continue
        kept.append(item)
        seen.setdefault(doc, []).append(sh)
    return kept, skipped
