import pytest
from pdf_fixtures import load_fixture_pages

from app.ingestion.cleaner import clean_pages
from app.text_utils import normalize_ws, reflow


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("a  b\tc\n\nd\r\n e ", "a b c d e"),
        ("", ""),
        ("   \n\t", ""),
        ("already clean", "already clean"),
    ],
)
def test_normalize_ws(raw: str, expected: str) -> None:
    assert normalize_ws(raw) == expected


def test_reflow_joins_single_line_breaks_and_keeps_paragraphs() -> None:
    text = "The pilot climbed\nto 10,000 ft.\n\nThe autopilot\ndisengaged."
    assert reflow(text) == "The pilot climbed to 10,000 ft.\n\nThe autopilot disengaged."


def test_reflow_treats_whitespace_only_lines_as_paragraph_breaks() -> None:
    assert reflow("one\ntwo\n  \t\n\n three\n") == "one two\n\nthree"


def test_reflow_keeps_real_hyphen_without_adding_space() -> None:
    assert reflow("the twin-\nengine airplane") == "the twin-engine airplane"
    assert reflow("Recommendations A-99-\n61, and A-15") == "Recommendations A-99-61, and A-15"


def test_reflow_keeps_space_after_a_standalone_dash() -> None:
    assert reflow("Moderate -\nNone - Mist") == "Moderate - None - Mist"


def test_reflow_changes_only_whitespace() -> None:
    for page in clean_pages(load_fixture_pages("ANC21LA073_pages_1-2.txt")).pages:
        assert "".join(reflow(page.text).split()) == "".join(page.text.split())


def test_quote_from_reflowed_prompt_matches_chunk_after_same_reflow() -> None:
    # The citation check (Phase 5) must normalize the chunk the SAME way the
    # prompt showed it, or hyphen-joined quotes like "twin-engine" will not match.
    chunk = "The pilot of the twin-\nengine airplane reported a loss of power."
    quote = "twin-engine airplane reported"
    assert quote not in normalize_ws(chunk)
    assert quote in normalize_ws(reflow(chunk))
