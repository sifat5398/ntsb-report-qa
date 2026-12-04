"""Measure chunking presets on real PDFs (local only: the PDFs are git-ignored).

Usage (from the repo root):
    cd backend && uv run python ../scripts/measure_chunks.py ../data/raw/samples

Also re-checks, on the real files, that every chunk is an exact slice of its
pages and that no body text is lost.
"""

from __future__ import annotations

import statistics
import sys
from pathlib import Path

from app.ingestion.chunker import PRESETS, Chunk, chunk_pages
from app.ingestion.cleaner import clean_pages
from app.ingestion.headings import heading_at
from app.ingestion.models import Page
from app.ingestion.parser import parse_pdf

TINY_CHARS = 100


def check(chunks: list[Chunk], pages: tuple[Page, ...]) -> tuple[bool, int]:
    by_number = {p.number: p.text for p in pages}
    exact = all(
        c.text == "\n".join(by_number[s.page][s.start : s.end] for s in c.spans) for c in chunks
    )
    covered = {(s.page, k) for c in chunks for s in c.spans for k in range(s.start, s.end)}
    missing = 0
    for page in pages:
        lines, offset = page.text.split("\n"), 0
        for i, line in enumerate(lines):
            if heading_at(lines, i) is None:
                missing += sum(
                    (page.number, offset + j) not in covered
                    for j, ch in enumerate(line)
                    if not ch.isspace()
                )
            offset += len(line) + 1
    return exact, missing


def spread(values: list[int]) -> str:
    v = sorted(values)
    return (
        f"min={v[0]} p25={v[len(v) // 4]} median={int(statistics.median(v))} "
        f"p75={v[3 * len(v) // 4]} p90={v[int(0.9 * len(v))]} max={v[-1]}"
    )


def main(folder: Path) -> None:
    docs = {p.stem: clean_pages(parse_pdf(p)).pages for p in sorted(folder.glob("*.pdf"))}
    for name, config in PRESETS.items():
        print(f"\n=== preset '{name}': max_chars={config.max_chars} overlap={config.overlap_chars}")
        all_chunks: list[Chunk] = []
        for stem, pages in docs.items():
            chunks = chunk_pages(pages, config)
            exact, missing = check(chunks, pages)
            crossing = sum(c.page_start != c.page_end for c in chunks)
            print(
                f"  {stem}: {len(chunks):>3} chunks | exact slices: {exact} | "
                f"missing body chars: {missing} | cross-page: {crossing}"
            )
            all_chunks += chunks
        sizes = [len(c.text) for c in all_chunks]
        overlapped = [c for c in all_chunks if c.overlap_chars]
        print(f"  TOTAL chunks: {len(all_chunks)}")
        print(f"  size (chars): {spread(sizes)}")
        print(f"  under {TINY_CHARS} chars: {sum(s < TINY_CHARS for s in sizes)}")
        print(
            f"  with overlap: {len(overlapped)} of {len(all_chunks)}"
            + (
                f" (overlap chars: {spread([c.overlap_chars for c in overlapped])})"
                if overlapped
                else ""
            )
        )
        print(f"  cross-page: {sum(c.page_start != c.page_end for c in all_chunks)}")
        tiny = [c for c in all_chunks if len(c.text) < TINY_CHARS]
        for c in tiny:
            print(f"    tiny: [{c.section}] {c.text[:60]!r}")


if __name__ == "__main__":
    main(Path(sys.argv[1] if len(sys.argv) > 1 else "../data/raw/samples"))
