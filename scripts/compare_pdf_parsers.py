"""Compare pypdf and pdfplumber text extraction on real NTSB PDFs.

Usage (from the repo root):
    cd backend && uv run python ../scripts/compare_pdf_parsers.py ../data/raw/samples

Prints measured numbers only. Nothing here is hard-coded per file.
pdfplumber is a dev-only dependency, used just for this comparison.
"""

from __future__ import annotations

import re
import sys
import time
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

import pdfplumber
import pypdf

PAGE_MARKER = re.compile(r"\bPage \d+ of \d+\b")
EDGE_LINES = 3  # how many non-blank lines at the top and bottom count as "edge"
LONG_TOKEN = 25  # tokens longer than this usually mean lost spaces ("glued words")


def extract_pypdf(path: Path) -> list[str]:
    reader = pypdf.PdfReader(path)
    return [page.extract_text() or "" for page in reader.pages]


def extract_pdfplumber(path: Path) -> list[str]:
    with pdfplumber.open(path) as pdf:
        return [page.extract_text() or "" for page in pdf.pages]


def digits_normalized(line: str) -> str:
    return re.sub(r"\d+", "#", " ".join(line.split()))


@dataclass
class Stats:
    pages: int = 0
    seconds: float = 0.0
    chars: int = 0
    non_ws_chars: int = 0
    words: int = 0
    blank_lines: int = 0
    marker_lines: int = 0
    marker_at_top: int = 0
    marker_at_bottom: int = 0
    repeating_edge_lines: int = 0
    hyphen_line_ends: int = 0
    glued_tokens: int = 0
    lowercase_fragments: int = 0


def measure(pages: list[str], seconds: float) -> tuple[Stats, Counter[str]]:
    s = Stats(pages=len(pages), seconds=seconds)
    words: Counter[str] = Counter()
    edge_counts: Counter[str] = Counter()
    for text in pages:
        lines = text.split("\n")
        non_blank = [ln for ln in lines if ln.strip()]
        s.chars += len(text)
        s.non_ws_chars += sum(not c.isspace() for c in text)
        s.blank_lines += len(lines) - len(non_blank)
        tokens = text.split()
        s.words += len(tokens)
        words.update(tokens)
        s.glued_tokens += sum(len(t) > LONG_TOKEN and "http" not in t for t in tokens)
        top, bottom = non_blank[:EDGE_LINES], non_blank[-EDGE_LINES:]
        for ln in non_blank:
            if PAGE_MARKER.search(ln):
                s.marker_lines += 1
                s.marker_at_top += ln in top
                s.marker_at_bottom += ln in bottom
            stripped = ln.rstrip()
            if stripped.endswith("-") and len(stripped) > 1:
                s.hyphen_line_ends += 1
            toks = ln.split()
            if 1 <= len(toks) <= 2 and toks[0][0].islower():
                s.lowercase_fragments += 1
        edge_counts.update({digits_normalized(ln) for ln in top + bottom})
    threshold = max(2, len(pages) // 2)
    repeating = {k for k, v in edge_counts.items() if v >= threshold}
    for text in pages:
        non_blank = [ln for ln in text.split("\n") if ln.strip()]
        edge = non_blank[:EDGE_LINES] + non_blank[-EDGE_LINES:]
        s.repeating_edge_lines += sum(digits_normalized(ln) in repeating for ln in edge)
    return s, words


def run(name: str, fn: Callable[[Path], list[str]], path: Path) -> tuple[Stats, Counter[str]]:
    t0 = time.perf_counter()
    pages = fn(path)
    return measure(pages, time.perf_counter() - t0)


ROWS = [
    ("pages", "pages"),
    ("seconds", "seconds"),
    ("chars (all)", "chars"),
    ("chars (non-whitespace)", "non_ws_chars"),
    ("words", "words"),
    ("blank lines (paragraph breaks)", "blank_lines"),
    ("'Page N of M' lines", "marker_lines"),
    ("  ... in top 3 lines", "marker_at_top"),
    ("  ... in bottom 3 lines", "marker_at_bottom"),
    ("repeating edge lines", "repeating_edge_lines"),
    ("lines ending in '-'", "hyphen_line_ends"),
    (f"glued tokens (>{LONG_TOKEN} chars)", "glued_tokens"),
    ("lowercase 1-2 word fragment lines", "lowercase_fragments"),
]


def main(folder: Path) -> None:
    totals = {"pypdf": Stats(), "pdfplumber": Stats()}
    for path in sorted(folder.glob("*.pdf")):
        a, wa = run("pypdf", extract_pypdf, path)
        b, wb = run("pdfplumber", extract_pdfplumber, path)
        print(f"\n=== {path.name}")
        print(f"{'metric':<36}{'pypdf':>12}{'pdfplumber':>12}")
        for label, attr in ROWS:
            va, vb = getattr(a, attr), getattr(b, attr)
            fmt = "{:>12.2f}" if isinstance(va, float) else "{:>12}"
            print(f"{label:<36}" + fmt.format(va) + fmt.format(vb))
        only_a, only_b = wa - wb, wb - wa
        print(f"{'words only in pypdf':<36}{sum(only_a.values()):>12}")
        print(f"{'words only in pdfplumber':<36}{'':>12}{sum(only_b.values()):>12}")
        print("  sample only-pypdf:     ", list(only_a)[:8])
        print("  sample only-pdfplumber:", list(only_b)[:8])
        for name, st in (("pypdf", a), ("pdfplumber", b)):
            tot = totals[name]
            for _, attr in ROWS:
                setattr(tot, attr, getattr(tot, attr) + getattr(st, attr))
    file_count = len(list(folder.glob("*.pdf")))
    print(f"\n=== TOTAL ({file_count} files)")
    print(f"{'metric':<36}{'pypdf':>12}{'pdfplumber':>12}")
    for label, attr in ROWS:
        va, vb = getattr(totals["pypdf"], attr), getattr(totals["pdfplumber"], attr)
        fmt = "{:>12.2f}" if isinstance(va, float) else "{:>12}"
        print(f"{label:<36}" + fmt.format(va) + fmt.format(vb))


if __name__ == "__main__":
    main(Path(sys.argv[1] if len(sys.argv) > 1 else "../data/raw/samples"))
