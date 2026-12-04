import pytest

from app.ingestion.headings import heading_at, is_template_heading


@pytest.mark.parametrize(
    "line",
    ["Analysis", "Probable Cause and Findings", "Pilot Information (A1)", "Flight recorders"],
)
def test_template_headings_match_without_blank_lines(line: str) -> None:
    # Template headings are usually followed directly by text (measured, D-018).
    lines = ["Flight Conducted Under: Part 135", line, "The pilot reported..."]
    assert heading_at(lines, 1) == line


@pytest.mark.parametrize(
    "line",
    ["Analysis of the engine", "analysis", "Pilot Information (B1)", "Held:", "Persons:"],
)
def test_near_misses_are_not_template_headings(line: str) -> None:
    assert not is_template_heading(line)


def test_caps_heading_needs_blank_line_before_and_after() -> None:
    assert heading_at(["text.", "", "PERSONNEL INFORMATION", "", "The pilot..."], 2) is not None
    assert heading_at(["PERSONNEL INFORMATION", "", "The pilot..."], 0) is not None  # page edge
    assert heading_at(["Registered Owner: ACME", "ENTERPRISES LLC", "Operator: X"], 1) is None


@pytest.mark.parametrize("line", ["(35ME)", "WI (A2)", "/ N/A", "N97HA", "PART 135 OPERATIONS"])
def test_short_caps_fragments_are_not_headings(line: str) -> None:
    assert heading_at(["", line, ""], 1) is None


def test_lowercase_fragment_is_not_a_heading() -> None:
    assert heading_at(["", "accident", ""], 1) is None


def test_markdown_headings_only_when_enabled() -> None:
    assert heading_at(["## Weather information"], 0, markdown=True) == "Weather information"
    assert heading_at(["## Weather information"], 0) is None
