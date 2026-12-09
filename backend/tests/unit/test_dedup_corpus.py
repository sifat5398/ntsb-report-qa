"""Pin the 0.5 Jaccard threshold on the real corpus (D-029). Marker `corpus`:
local PDFs and the manifest only, no network; FAILS (never skips) when missing."""

from itertools import combinations

import pytest

from app.corpus.manifest import MANIFEST_PATH, RAW_ROOT, read_manifest
from app.ingestion.pipeline import prepare_file
from app.retrieval.dedup import DUPLICATE_JACCARD, jaccard, shingles

REPEATING = {"LAX08FA265", "DCA12CA021"}  # one full report per aircraft (D-027)


@pytest.mark.corpus
def test_only_the_two_repeating_reports_have_pairs_at_the_threshold() -> None:
    entries = read_manifest(MANIFEST_PATH)
    assert len(entries) >= 24
    print(f"\n{'preset':<7}{'report':<12}{'pairs >= 0.5':>13}{'max pair':>10}")
    for preset in ("small", "large"):
        hits: dict[str, int] = {}
        best_other = 0.0
        for e in entries:
            path = RAW_ROOT / e.path
            assert path.is_file(), f"{path} is missing"
            prepared = prepare_file(path, path.read_bytes(), meta=e)
            sh = [shingles(c.text) for c in prepared.chunks[preset]]
            values = [jaccard(x, y) for x, y in combinations(sh, 2)]
            top = max(values, default=0.0)
            count = sum(1 for v in values if v >= DUPLICATE_JACCARD)
            if count:
                hits[e.accident_number] = count
                print(f"{preset:<7}{e.accident_number:<12}{count:>13}{top:>10.2f}")
            elif e.accident_number not in REPEATING:
                best_other = max(best_other, top)
        print(f"{preset:<7}{'others':<12}{0:>13}{best_other:>10.2f}")
        assert set(hits) == REPEATING
        assert best_other < DUPLICATE_JACCARD
