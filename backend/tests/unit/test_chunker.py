from collections.abc import Sequence

import pytest
from pdf_fixtures import load_fixture_pages

from app.ingestion.chunker import LARGE, PRESETS, SMALL, Chunk, ChunkerConfig, chunk_pages
from app.ingestion.cleaner import clean_pages
from app.ingestion.headings import heading_at
from app.ingestion.models import Page

FIXTURES = ["ANC21LA073_pages_1-2.txt", "synthetic_report_4_pages.txt"]
TINY = ChunkerConfig(max_chars=120, overlap_chars=60)
CONFIGS = [SMALL, LARGE, TINY]


def cleaned(name: str) -> tuple[Page, ...]:
    return clean_pages(load_fixture_pages(name)).pages


def assert_exact_slices(chunks: Sequence[Chunk], pages: Sequence[Page]) -> None:
    by_number = {p.number: p.text for p in pages}
    for c in chunks:
        assert c.text == "\n".join(by_number[s.page][s.start : s.end] for s in c.spans)
        assert (c.page_start, c.page_end) == (c.spans[0].page, c.spans[-1].page)


def body_chars(pages: Sequence[Page]) -> set[tuple[int, int]]:
    """(page, offset) of every non-whitespace char outside heading lines."""
    out: set[tuple[int, int]] = set()
    for page in pages:
        lines = page.text.split("\n")
        offset = 0
        for i, line in enumerate(lines):
            if heading_at(lines, i) is None:
                out |= {(page.number, offset + j) for j, ch in enumerate(line) if not ch.isspace()}
            offset += len(line) + 1
    return out


# --- core guarantees on the committed fixtures (CI can run these) -----------


@pytest.mark.parametrize("name", FIXTURES)
@pytest.mark.parametrize("config", CONFIGS)
def test_no_empty_chunks_and_exact_slices(name: str, config: ChunkerConfig) -> None:
    pages = cleaned(name)
    chunks = chunk_pages(pages, config)
    assert chunks
    assert all(c.text.strip() for c in chunks)
    assert_exact_slices(chunks, pages)


@pytest.mark.parametrize("name", FIXTURES)
@pytest.mark.parametrize("config", CONFIGS)
def test_no_text_is_lost(name: str, config: ChunkerConfig) -> None:
    pages = cleaned(name)
    spans = [s for c in chunk_pages(pages, config) for s in c.spans]
    covered = {(s.page, k) for s in spans for k in range(s.start, s.end)}
    missing = body_chars(pages) - covered
    assert not missing


@pytest.mark.parametrize("name", FIXTURES)
@pytest.mark.parametrize("config", CONFIGS)
def test_chunks_respect_max_chars(name: str, config: ChunkerConfig) -> None:
    assert all(len(c.text) <= config.max_chars for c in chunk_pages(cleaned(name), config))


@pytest.mark.parametrize("config", CONFIGS)
def test_indexes_are_0_to_n_without_gaps(config: ChunkerConfig) -> None:
    chunks = chunk_pages(cleaned(FIXTURES[0]), config)
    assert [c.index for c in chunks] == list(range(len(chunks)))


@pytest.mark.parametrize("config", CONFIGS)
def test_same_input_gives_same_chunks(config: ChunkerConfig) -> None:
    pages = cleaned(FIXTURES[0])
    assert chunk_pages(pages, config) == chunk_pages(list(pages), config)


def test_heading_lines_are_not_in_chunk_text() -> None:
    for c in chunk_pages(cleaned(FIXTURES[0]), SMALL):
        assert "Probable Cause and Findings" not in c.text.split("\n")


# --- sections ----------------------------------------------------------------


def test_real_excerpt_sections() -> None:
    chunks = chunk_pages(cleaned(FIXTURES[0]), LARGE)
    sections = list(dict.fromkeys(c.section for c in chunks))
    assert sections == [
        "Aviation Investigation Final Report",
        "Analysis",
        "Probable Cause and Findings",
    ]
    probable = [c for c in chunks if c.section == "Probable Cause and Findings"]
    assert "unexpected encounter with supercooled liquid droplets" in probable[0].text


def test_chunks_never_cross_sections() -> None:
    pages = [Page(1, "Analysis\n" + "Alpha line one.\n" * 5 + "Findings\n" + "Bravo line.\n" * 5)]
    for c in chunk_pages(pages, TINY):
        assert ("Alpha" in c.text) != ("Bravo" in c.text)
        assert c.section == ("Analysis" if "Alpha" in c.text else "Findings")


def test_overlap_never_crosses_sections() -> None:
    pages = [Page(1, "Analysis\n" + "Alpha line one.\n" * 9 + "Findings\n" + "Bravo line.\n" * 9)]
    chunks = chunk_pages(pages, TINY)
    first_findings = next(c for c in chunks if c.section == "Findings")
    assert first_findings.overlap_chars == 0
    assert any(c.overlap_chars > 0 for c in chunks)  # overlap does happen inside a section


def test_overlap_text_is_repeated_from_previous_chunk() -> None:
    pages = [Page(1, "Analysis\n" + "\n".join(f"Line number {w} here." for w in "abcdefghij"))]
    chunks = chunk_pages(pages, TINY)
    for prev, cur in zip(chunks, chunks[1:], strict=False):
        if cur.overlap_chars:
            assert prev.text.endswith(cur.text[: cur.overlap_chars])


def test_empty_section_between_two_headings_gives_no_chunk() -> None:
    # Real case in ANC10FA064: "PERSONNEL INFORMATION" directly followed by "Pilot Information".
    page = Page(
        4,
        "covered terrain, which was surrounded by trees.\n\nPERSONNEL INFORMATION\n\n"
        "Pilot Information\n\nThe 38 year old pilot held a commercial pilot certificate.",
    )
    chunks = chunk_pages([page], SMALL)
    assert [c.section for c in chunks] == [None, "Pilot Information"]
    assert "PERSONNEL INFORMATION" not in {c.section for c in chunks}


def test_document_with_only_headings_gives_no_chunks() -> None:
    assert chunk_pages([Page(1, "Analysis\n\nFindings"), Page(2, "")], SMALL) == []


def test_tiny_section_is_kept_as_one_small_chunk() -> None:
    chunks = chunk_pages([Page(1, "COMMUNICATIONS\n\nNone reported.\n\nFindings\nX.")], SMALL)
    assert [(c.section, c.text) for c in chunks] == [
        ("COMMUNICATIONS", "None reported."),
        ("Findings", "X."),
    ]


# --- pages -------------------------------------------------------------------


def test_chunk_crossing_a_page_break_tracks_both_pages() -> None:
    pages = [
        Page(1, "Analysis\nThe NTSB issued recommendations to the Federal"),
        Page(2, "Aviation Administration (FAA) about icing.\nFindings\nIcing."),
    ]
    chunks = chunk_pages(pages, SMALL)
    first = chunks[0]
    assert (first.page_start, first.page_end) == (1, 2)
    assert first.text == (
        "The NTSB issued recommendations to the Federal\nAviation Administration (FAA) about icing."
    )
    assert [(s.page, s.start) for s in first.spans] == [(1, 9), (2, 0)]
    assert (chunks[1].page_start, chunks[1].page_end) == (2, 2)


def test_page_numbers_follow_the_page_objects_not_list_positions() -> None:
    chunks = chunk_pages([Page(7, "Analysis\nText on page seven.")], SMALL)
    assert (chunks[0].page_start, chunks[0].page_end) == (7, 7)


# --- long lines (Markdown often has a whole paragraph on one line) -----------


def test_long_line_is_split_at_spaces_and_stays_exact() -> None:
    line = " ".join(f"word{i:03d}" for i in range(60))  # 479 chars, one line
    pages = [Page(1, "# Notes\n" + line)]
    chunks = chunk_pages(pages, TINY, markdown=True)
    assert len(chunks) > 1
    assert all(len(c.text) <= TINY.max_chars for c in chunks)
    assert all(c.section == "Notes" for c in chunks)
    assert_exact_slices(chunks, pages)
    assert " ".join(c.text[c.overlap_chars :].strip() for c in chunks) == line


def test_single_word_longer_than_max_is_kept_whole() -> None:
    word = "x" * 300
    chunks = chunk_pages([Page(1, f"Analysis\nshort {word} tail")], TINY)
    assert any(c.text == word for c in chunks)


# --- config ------------------------------------------------------------------


def test_presets() -> None:
    assert PRESETS == {"small": SMALL, "large": LARGE}
    assert (SMALL.max_chars, SMALL.overlap_chars) == (800, 100)
    assert (LARGE.max_chars, LARGE.overlap_chars) == (2000, 200)


@pytest.mark.parametrize(("max_chars", "overlap"), [(0, 0), (100, 100), (100, -1)])
def test_invalid_config_is_rejected(max_chars: int, overlap: int) -> None:
    with pytest.raises(ValueError):
        ChunkerConfig(max_chars=max_chars, overlap_chars=overlap)
