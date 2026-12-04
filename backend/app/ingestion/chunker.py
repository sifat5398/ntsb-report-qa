"""Split cleaned pages into chunks for retrieval.

Guarantees (DECISIONS.md D-017, D-018):
- Chunk text is an EXACT copy of the cleaned page text. For a chunk that
  crosses a page break, it is the slices of each page joined by "\\n", and
  `spans` says exactly which characters of which page were used.
- A chunk never crosses a section boundary. Heading lines are not in chunk
  text; the heading is stored in `section`.
- Cuts happen between paragraphs if possible, then between lines, and only
  inside a line (at a space) when one line is longer than `max_chars`.
- Same input -> same chunks; indexes are 0..n-1 with no gaps.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from app.ingestion.headings import heading_at
from app.ingestion.models import Page


@dataclass(frozen=True, slots=True)
class ChunkerConfig:
    max_chars: int
    overlap_chars: int

    def __post_init__(self) -> None:
        if self.max_chars <= 0:
            raise ValueError("max_chars must be positive")
        if not 0 <= self.overlap_chars < self.max_chars:
            raise ValueError("overlap_chars must be >= 0 and smaller than max_chars")


# Sizes chosen from measured paragraph/section lengths (D-018). Overlap is
# whole lines only, so with ~80-100 char lines it is at most 1 or 2 lines.
SMALL = ChunkerConfig(max_chars=800, overlap_chars=100)
LARGE = ChunkerConfig(max_chars=2000, overlap_chars=200)
PRESETS: dict[str, ChunkerConfig] = {"small": SMALL, "large": LARGE}


@dataclass(frozen=True, slots=True)
class Span:
    """Characters [start, end) of the cleaned text of page `page`."""

    page: int
    start: int
    end: int


@dataclass(frozen=True, slots=True)
class Chunk:
    index: int
    text: str
    section: str | None
    page_start: int
    page_end: int
    spans: tuple[Span, ...]
    overlap_chars: int  # leading characters repeated from the previous chunk


@dataclass(frozen=True, slots=True)
class _Unit:
    """A line, or a piece of a too-long line, inside one page."""

    page_index: int
    start: int
    end: int


@dataclass
class _Section:
    name: str | None
    paragraphs: list[list[_Unit]]


def _split_long_line(page_index: int, start: int, text: str, max_chars: int) -> list[_Unit]:
    units: list[_Unit] = []
    offset = 0
    while len(text) - offset > max_chars:
        cut = text.rfind(" ", offset, offset + max_chars + 1)
        if cut <= offset:  # one word longer than max_chars: keep it whole
            cut = text.find(" ", offset + max_chars)
            if cut == -1:
                break
        units.append(_Unit(page_index, start + offset, start + cut))
        offset = cut + 1
        while offset < len(text) and text[offset] == " ":
            offset += 1
    units.append(_Unit(page_index, start + offset, start + len(text)))
    return units


def _sections(pages: Sequence[Page], max_chars: int, markdown: bool) -> list[_Section]:
    sections = [_Section(name=None, paragraphs=[[]])]
    for page_index, page in enumerate(pages):
        lines = page.text.split("\n")
        offset = 0
        for i, line in enumerate(lines):
            start, offset = offset, offset + len(line) + 1
            current = sections[-1]
            if not line.strip():
                if current.paragraphs[-1]:
                    current.paragraphs.append([])
                continue
            name = heading_at(lines, i, markdown=markdown)
            if name is not None:
                sections.append(_Section(name=name, paragraphs=[[]]))
                continue
            # A page break is NOT a paragraph break: paragraphs often continue.
            current.paragraphs[-1].extend(_split_long_line(page_index, start, line, max_chars))
    for section in sections:
        section.paragraphs = [p for p in section.paragraphs if p]
    return sections


class _Builder:
    def __init__(self, pages: Sequence[Page], config: ChunkerConfig) -> None:
        self.pages = pages
        self.config = config
        self.chunks: list[Chunk] = []

    def spans(self, units: Sequence[_Unit]) -> list[Span]:
        spans: list[Span] = []
        for unit in units:
            number = self.pages[unit.page_index].number
            if spans and spans[-1].page == number:
                spans[-1] = Span(number, spans[-1].start, unit.end)
            else:
                spans.append(Span(number, unit.start, unit.end))
        return spans

    def text(self, units: Sequence[_Unit]) -> str:
        by_number = {p.number: p.text for p in self.pages}
        return "\n".join(by_number[s.page][s.start : s.end] for s in self.spans(units))

    def fits(self, units: Sequence[_Unit]) -> bool:
        return len(self.text(units)) <= self.config.max_chars

    def emit(self, units: Sequence[_Unit], n_overlap: int, section: str | None) -> None:
        spans = self.spans(units)
        overlap = len(self.text(units[:n_overlap])) if n_overlap else 0
        self.chunks.append(
            Chunk(
                index=len(self.chunks),
                text=self.text(units),
                section=section,
                page_start=spans[0].page,
                page_end=spans[-1].page,
                spans=tuple(spans),
                overlap_chars=overlap,
            )
        )

    def overlap_tail(self, units: Sequence[_Unit]) -> list[_Unit]:
        """Whole units from the end, within overlap_chars, never the whole chunk."""
        tail: list[_Unit] = []
        for unit in reversed(units[1:]):
            candidate = [unit, *tail]
            if len(self.text(candidate)) > self.config.overlap_chars:
                break
            tail = candidate
        return tail

    def pack(self, section: _Section) -> None:
        current: list[_Unit] = []
        n_overlap = 0

        def flush() -> None:
            nonlocal current, n_overlap
            if len(current) > n_overlap:
                self.emit(current, n_overlap, section.name)
                current = self.overlap_tail(current)
                n_overlap = len(current)

        for paragraph in section.paragraphs:
            if self.fits([*current, *paragraph]):
                current.extend(paragraph)
                continue
            flush()
            if self.fits([*current, *paragraph]):
                current.extend(paragraph)
                continue
            for unit in paragraph:
                if not self.fits([*current, unit]):
                    flush()
                    if not self.fits([*current, unit]):
                        current, n_overlap = [], 0  # overlap would push us over the limit
                current.append(unit)
        flush()


def chunk_pages(
    pages: Sequence[Page], config: ChunkerConfig = SMALL, *, markdown: bool = False
) -> list[Chunk]:
    builder = _Builder(pages, config)
    for section in _sections(pages, config.max_chars, markdown):
        builder.pack(section)
    return builder.chunks
