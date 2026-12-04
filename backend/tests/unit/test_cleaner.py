from pdf_fixtures import load_fixture_pages

from app.ingestion.cleaner import clean_pages, digit_key, normalize_line
from app.ingestion.models import Page, RemovedLine


def text_of(pages: tuple[Page, ...]) -> str:
    return "\n".join(p.text for p in pages)


# --- helpers ---------------------------------------------------------------


def test_digit_key_matches_page_headers_with_different_numbers() -> None:
    assert digit_key("Page 3 of 10 ANC21LA073") == digit_key("Page 4 of 10  ANC21LA073")


def test_normalize_line_only_touches_whitespace() -> None:
    assert normalize_line("  The pilot    feathered\tthe prop  ") == "The pilot feathered the prop"


# --- real NTSB excerpt (public domain) --------------------------------------


def test_real_excerpt_removes_both_page_headers_and_reports_them() -> None:
    result = clean_pages(load_fixture_pages("ANC21LA073_pages_1-2.txt"))
    assert result.removed == (
        RemovedLine(page=1, line="Page 1 of 10", reason="page_marker"),
        RemovedLine(page=2, line="Page 2 of 10 ANC21LA073", reason="page_marker"),
    )
    assert "Page 1 of 10" not in text_of(result.pages)
    assert "ANC21LA073" in result.pages[0].text  # the accident number in the body stays


def test_real_excerpt_keeps_page_numbers_and_body_text() -> None:
    result = clean_pages(load_fixture_pages("ANC21LA073_pages_1-2.txt"))
    assert [p.number for p in result.pages] == [1, 2]
    assert result.pages[0].text.startswith("Aviation Investigation Final Report")
    assert "Probable Cause and Findings" in result.pages[1].text.splitlines()
    assert "Probable Cause and Findings" not in result.pages[0].text


def test_real_excerpt_keeps_hyphen_at_line_end() -> None:
    # "A-99-" / "61" is a real line break inside "A-99-61"; it must stay as it is.
    lines = clean_pages(load_fixture_pages("ANC21LA073_pages_1-2.txt")).pages[1].text.splitlines()
    i = next(i for i, ln in enumerate(lines) if ln.endswith("A-99-"))
    assert lines[i + 1].startswith("61, and A-15-29")


def test_real_excerpt_loses_no_words_except_removed_lines() -> None:
    raw = load_fixture_pages("ANC21LA073_pages_1-2.txt")
    result = clean_pages(raw)
    raw_words = " ".join(p.text for p in raw).split()
    removed_words = " ".join(r.line for r in result.removed).split()
    assert len(text_of(result.pages).split()) == len(raw_words) - len(removed_words)


# --- synthetic report (our own text) ----------------------------------------


def test_repeating_footer_is_removed_on_every_page() -> None:
    result = clean_pages(load_fixture_pages("synthetic_report_4_pages.txt"))
    footers = [r for r in result.removed if r.reason == "repeating_edge"]
    assert [r.page for r in footers] == [1, 2, 3, 4]
    assert {r.line for r in footers} == {"Example Aviation Final Report XYZ99FA001"}
    assert "Example Aviation Final Report" not in text_of(result.pages)


def test_page_markers_removed_even_when_padded_with_spaces() -> None:
    result = clean_pages(load_fixture_pages("synthetic_report_4_pages.txt"))
    markers = [r for r in result.removed if r.reason == "page_marker"]
    assert [(r.page, r.line) for r in markers] == [
        (1, "Page 1 of 4"),
        (2, "Page 2 of 4 XYZ99FA001"),
        (3, "Page 3 of 4 XYZ99FA001"),
        (4, "Page 4 of 4 XYZ99FA001"),
    ]


def test_repeated_line_in_page_body_is_kept() -> None:
    # "Weather was reported as clear." is on pages 1-3, but not at the page edge
    # on page 1, so it must never be removed from the body.
    result = clean_pages(load_fixture_pages("synthetic_report_4_pages.txt"))
    assert "Weather was reported as clear." in result.pages[0].text
    assert all(r.line != "Weather was reported as clear." or r.page != 1 for r in result.removed)


def test_heading_at_page_edge_on_one_page_is_kept() -> None:
    result = clean_pages(load_fixture_pages("synthetic_report_4_pages.txt"))
    assert result.pages[2].text.splitlines()[0] == "Probable Cause and Findings"
    assert result.pages[3].text.splitlines()[0] == "Administrative Information"


def test_twin_engine_split_across_lines_is_not_joined_wrongly() -> None:
    lines = clean_pages(load_fixture_pages("synthetic_report_4_pages.txt")).pages[0].text
    assert "twinengine" not in lines
    assert "The pilot of the twin-\nengine airplane" in lines


def test_whitespace_cleaned_inside_lines_but_line_breaks_kept() -> None:
    page2 = clean_pages(load_fixture_pages("synthetic_report_4_pages.txt")).pages[1].text
    assert "The pilot feathered the propeller and\ncontinued toward" in page2


def test_blank_lines_collapsed_and_trimmed() -> None:
    page = Page(number=1, text="\n  \nFirst paragraph.\n\n   \n\nSecond paragraph.\n \n")
    assert clean_pages([page]).pages[0].text == "First paragraph.\n\nSecond paragraph."


def test_known_limit_repeated_sentence_at_page_edges_is_removed() -> None:
    # Documented trade-off (DECISIONS.md D-015): if the SAME sentence sits in the
    # top/bottom 3 lines of at least half the pages, it is treated as a header.
    # Every removal is listed in `removed`, so this stays auditable.
    first_lines = ["Alpha section.", "Bravo section.", "Charlie section."]
    pages = [Page(n, f"{first_lines[n - 1]}\nThe engine was intact.") for n in (1, 2, 3)]
    result = clean_pages(pages)
    assert {r.line for r in result.removed} == {"The engine was intact."}


def test_known_limit_edge_lines_differing_only_in_digits_count_as_repeats() -> None:
    # Digit normalization is what makes "Page 3 of 10" match "Page 4 of 10".
    # The side effect: other edge lines that differ only in numbers match too.
    pages = [Page(n, f"Climbed to {n},000 ft.\nAlpha {chr(64 + n)} body.") for n in (1, 2, 3)]
    removed = clean_pages(pages).removed
    assert [r.line for r in removed] == [f"Climbed to {n},000 ft." for n in (1, 2, 3)]


def test_short_documents_skip_repeat_detection() -> None:
    # With fewer than 3 pages, a line seen on both pages is not "repeating noise".
    pages = [Page(1, "Intro\nSame closing line"), Page(2, "More\nSame closing line")]
    result = clean_pages(pages)
    assert result.removed == ()
    assert result.pages[1].text == "More\nSame closing line"
