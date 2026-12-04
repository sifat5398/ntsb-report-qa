"""Print every line the cleaner removes from real PDFs, for a human to audit.

Usage (from the repo root):
    cd backend && uv run python ../scripts/audit_cleaning.py ../data/raw/samples
"""

from __future__ import annotations

import sys
from collections import Counter
from pathlib import Path

from app.ingestion.cleaner import clean_pages
from app.ingestion.parser import parse_pdf


def main(folder: Path) -> None:
    grand: Counter[str] = Counter()
    for path in sorted(folder.glob("*.pdf")):
        pages = parse_pdf(path)
        result = clean_pages(pages)
        lines_before = sum(len([ln for ln in p.text.splitlines() if ln.strip()]) for p in pages)
        lines_after = sum(len([ln for ln in p.text.splitlines() if ln]) for p in result.pages)
        reasons = Counter(r.reason for r in result.removed)
        grand.update(reasons)
        grand["pages"] += len(pages)
        print(
            f"\n=== {path.name}: {len(pages)} pages, non-blank lines {lines_before} -> "
            f"{lines_after}, removed {len(result.removed)} {dict(reasons)}"
        )
        for r in result.removed:
            print(f"  p{r.page:<3} {r.reason:<15} {r.line!r}")
    print(f"\nTOTAL: {dict(grand)}")


if __name__ == "__main__":
    main(Path(sys.argv[1] if len(sys.argv) > 1 else "../data/raw/samples"))
