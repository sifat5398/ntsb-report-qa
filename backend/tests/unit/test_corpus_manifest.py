"""PDF facts, the manifest file format and verification on tiny generated PDFs (D-026)."""

from pathlib import Path

import pytest
from pdf_fixtures import build_pdf

from app.corpus.facts import (
    OLD_FORMAT_MIN_CAPS_SHARE,
    count_aircraft,
    inspect_pages,
    inspect_pdf,
    sha256_bytes,
)
from app.corpus.manifest import (
    ManifestEntry,
    Rejection,
    read_manifest,
    read_rejected,
    verify,
    write_manifest,
    write_rejected,
)
from app.ingestion.models import Page
from app.ingestion.parser import ParseError

FILLER = "The airplane departed in visual conditions and the flight was uneventful until arrival."
NEW_TEMPLATE = f"""Aviation Investigation Final Report

Analysis

{FILLER}

Probable Cause and Findings

The National Transportation Safety Board determines the probable cause of this accident.

History of Flight

{FILLER}
"""
OLD_CAPS = f"""HISTORY OF FLIGHT

{FILLER}

PERSONNEL INFORMATION

{FILLER}

WRECKAGE AND IMPACT INFORMATION

{FILLER}

Probable Cause and Findings

The pilot's failure to maintain control.
"""
DATA_ONLY = f"""Aviation Investigation Final Report

Factual Information

{FILLER}
"""


def facts_of(text: str) -> tuple[str, float, bool]:
    f = inspect_pages([Page(1, text)], "x", 1)
    return f.era, f.caps_share, f.has_probable_cause


def test_new_template_report() -> None:
    assert facts_of(NEW_TEMPLATE) == ("new_template", 0.0, True)


def test_old_caps_report() -> None:
    era, share, probable_cause = facts_of(OLD_CAPS)
    assert era == "old_caps" and share >= OLD_FORMAT_MIN_CAPS_SHARE and probable_cause


def test_report_without_probable_cause_is_flagged() -> None:
    assert facts_of(DATA_ONLY)[2] is False


def test_first_lines_preview_has_at_most_15_lines() -> None:
    text = "\n".join(f"Line {i} of the report with enough words in it." for i in range(40))
    lines = inspect_pages([Page(1, text)], "x", 1).first_lines
    assert len(lines) == 15 and lines[0] == "Line 0 of the report with enough words in it."


def pdf(n_pages: int) -> bytes:
    # Each page different: the cleaner drops lines repeated on every page (page headers).
    pages = [
        [f"Section {i} heading", *[f"Page {i}, line {j}: {FILLER}" for j in range(3)]]
        for i in range(n_pages)
    ]
    pages[0] = ["Probable Cause and Findings", "The pilot's failure to maintain control.", FILLER]
    return build_pdf(pages)


def test_inspect_pdf_end_to_end() -> None:
    data = pdf(3)
    facts = inspect_pdf(data)
    assert (facts.page_count, facts.sha256, facts.bytes) == (3, sha256_bytes(data), len(data))
    assert facts.has_probable_cause


@pytest.mark.parametrize(
    ("text", "count"),
    [
        ("Registration: N193AZ (A1); N221EL (A2) Aircraft: Rotorway", 2),  # CEN23FA333 page 1
        ("Aircraft and Owner/Operator Information (A1)\n...\nOwner/Operator Information (A2)", 2),
        ("Aircraft and Owner/Operator Information\nRegistration: N9290Z", 1),  # one aircraft
        ("The fuel was grade (A1) and the pilot held class (A2) medical", 1),  # not aircraft tags
        # Older layout (LAX08FA265, DCA12CA021): no tags, one full report copy per aircraft,
        # each with its own "Aircraft Make: ... Registration: ..." line.
        (
            "Aircraft and Owner/Operator Information\nAircraft Make: Cessna Registration: N758NH\n"
            "...\nAircraft and Owner/Operator Information\n"
            "Aircraft Make: Cirrus Design Corp. Registration: N8341",
            2,
        ),
        (  # the same registration twice is still one aircraft
            "Aircraft Make: Boeing Registration: N583NW\n"
            "Aircraft Make: Boeing Registration: N583NW",
            1,
        ),
    ],
)
def test_aircraft_count_from_the_text(text: str, count: int) -> None:
    assert count_aircraft(text) == count


def test_pdf_without_text_is_a_parse_error() -> None:
    with pytest.raises(ParseError):
        inspect_pdf(build_pdf([["x"], ["y"]]))


def entry(path: str, data: bytes, pages: int, number: str = "TST20FA001") -> ManifestEntry:
    return ManifestEntry(
        accident_number=number,
        title="Cessna 172, N123TS, Testville, AK",
        event_date="2020-06-01",
        source_url=f"https://example.invalid/{number}.pdf",
        path=path,
        sha256=sha256_bytes(data),
        bytes=len(data),
        page_count=pages,
        format="new_template",
        fatal=True,
        aircraft_count=1,
        group="new_template/fatal",
        selection_rank=4,
        reason="rank 4 in new_template/fatal; 2 pages; Probable Cause found",
    )


def test_manifest_and_rejections_round_trip(tmp_path: Path) -> None:
    entries = [entry("corpus/B.pdf", b"b", 2, "TST20FA002"), entry("corpus/A.pdf", b"a", 1)]
    write_manifest(tmp_path / "manifest.csv", entries)
    back = read_manifest(tmp_path / "manifest.csv")
    assert back == sorted(entries, key=lambda e: e.accident_number)  # stable, diff-friendly
    rejected = [Rejection("TST19FA009", "2019-01-02", "u", "old_caps/fatal", 7, "31 pages > 25")]
    write_rejected(tmp_path / "rejected.csv", rejected)
    assert read_rejected(tmp_path / "rejected.csv") == rejected
    assert read_manifest(tmp_path / "missing.csv") == []


def test_a_manifest_with_other_columns_is_refused(tmp_path: Path) -> None:
    (tmp_path / "manifest.csv").write_text("accident_number,title\nX,Y\n")
    with pytest.raises(ValueError, match="columns"):
        read_manifest(tmp_path / "manifest.csv")


@pytest.fixture
def raw(tmp_path: Path) -> Path:
    (tmp_path / "samples").mkdir()
    (tmp_path / "corpus").mkdir()
    return tmp_path


def test_verify_passes_on_matching_files(raw: Path) -> None:
    data = pdf(2)
    (raw / "corpus" / "TST20FA001.pdf").write_bytes(data)
    report = verify([entry("corpus/TST20FA001.pdf", data, 2)], raw)
    assert report.ok and report.checked == 1 and report.not_in_manifest == []


def test_verify_finds_every_kind_of_problem(raw: Path) -> None:
    good, changed = pdf(2), pdf(3)
    (raw / "corpus" / "SHA.pdf").write_bytes(changed)  # manifest says `good`
    (raw / "corpus" / "PAGES.pdf").write_bytes(good)  # manifest says 5 pages
    (raw / "samples" / "EXTRA.pdf").write_bytes(good)  # not listed
    entries = [
        entry("corpus/SHA.pdf", good, 2),
        entry("corpus/PAGES.pdf", good, 5),
        entry("corpus/GONE.pdf", good, 2),
    ]
    report = verify(entries, raw)
    assert not report.ok
    assert report.sha256_mismatch == ["corpus/SHA.pdf"]
    assert report.page_count_mismatch == ["corpus/PAGES.pdf: 2 pages, manifest 5"]
    assert report.missing == ["corpus/GONE.pdf"]
    assert report.not_in_manifest == ["samples/EXTRA.pdf"]
