"""Remove page headers/footers and whitespace noise, keeping line structure.

Rules (measured on 5 real NTSB PDFs, see DECISIONS.md D-015):

1. Only the first EDGE_LINES and last EDGE_LINES non-blank lines of a page can
   be removed. Body text in the middle of a page is never deleted.
2. An edge line that starts with "Page N of M" is removed ("page_marker").
   Page 1 of NTSB reports has "Page 1 of 10" alone, while later pages have
   "Page 2 of 10 ANC21LA073", so rule 3 alone would miss page 1.
3. An edge line whose digit-normalized form ("Page # of # ANC#LA#") appears at
   the edge of at least half the pages (and at least MIN_REPEAT_PAGES pages)
   is removed ("repeating_edge").
4. Whitespace is cleaned only INSIDE each line (runs of spaces become one,
   ends are stripped). Line breaks are kept because the chunker uses lines to
   find section headings. Several blank lines in a row become one blank line
   (a paragraph break); blank lines at the start/end of a page are dropped.
5. Hyphens at line ends are NOT touched. In the 5 sample PDFs all 10 of them
   were real hyphens ("grass-covered", "A-99-61"), so joining would corrupt text.

Every removed line is returned with its page number so the cleaning can be audited.
"""

from __future__ import annotations

import math
import re
from collections import Counter
from collections.abc import Sequence

from app.ingestion.models import CleanResult, Page, RemovedLine

EDGE_LINES = 3
MIN_REPEAT_PAGES = 3
PAGE_MARKER = re.compile(r"^Page \d+ of \d+\b")
_DIGITS = re.compile(r"\d+")


def normalize_line(line: str) -> str:
    """Collapse whitespace inside one line and strip its ends."""
    return " ".join(line.split())


def digit_key(line: str) -> str:
    """'Page 3 of 10 ANC21LA073' and 'Page 4 of 10 ANC21LA073' get the same key."""
    return _DIGITS.sub("#", normalize_line(line))


def _edge_indexes(lines: Sequence[str]) -> set[int]:
    """Indexes of the first and last EDGE_LINES non-blank lines."""
    non_blank = [i for i, ln in enumerate(lines) if ln]
    return set(non_blank[:EDGE_LINES]) | set(non_blank[-EDGE_LINES:])


def _repeating_keys(pages: Sequence[list[str]]) -> set[str]:
    if len(pages) < MIN_REPEAT_PAGES:
        return set()
    counts: Counter[str] = Counter()
    for lines in pages:
        counts.update({digit_key(lines[i]) for i in _edge_indexes(lines)})
    needed = max(MIN_REPEAT_PAGES, math.ceil(len(pages) / 2))
    return {key for key, n in counts.items() if n >= needed}


def _tidy_blank_lines(lines: list[str]) -> str:
    out: list[str] = []
    for ln in lines:
        if ln or (out and out[-1]):
            out.append(ln)
    while out and not out[-1]:
        out.pop()
    return "\n".join(out)


def clean_pages(pages: Sequence[Page]) -> CleanResult:
    normalized = [[normalize_line(ln) for ln in p.text.splitlines()] for p in pages]
    repeating = _repeating_keys(normalized)

    cleaned: list[Page] = []
    removed: list[RemovedLine] = []
    for page, lines in zip(pages, normalized, strict=True):
        edges = _edge_indexes(lines)
        kept: list[str] = []
        for i, line in enumerate(lines):
            if i in edges and PAGE_MARKER.match(line):
                removed.append(RemovedLine(page.number, line, "page_marker"))
            elif i in edges and digit_key(line) in repeating:
                removed.append(RemovedLine(page.number, line, "repeating_edge"))
            else:
                kept.append(line)
        cleaned.append(Page(number=page.number, text=_tidy_blank_lines(kept)))
    return CleanResult(pages=tuple(cleaned), removed=tuple(removed))
