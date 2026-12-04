import io
from dataclasses import FrozenInstanceError
from pathlib import Path

import pytest
from pdf_fixtures import build_pdf, encrypt_pdf
from pypdf import PdfReader

from app.ingestion.models import Page
from app.ingestion.parser import (
    ParseError,
    ScannedPdfError,
    UnsupportedFileError,
    parse_file,
    parse_pdf,
)

# Long enough to pass the scanned-PDF check (MIN_CHARS_PER_PAGE non-space chars).
BODY = "The airplane departed runway 36 with full fuel and climbed to 3,000 feet msl."


def two_page_pdf() -> bytes:
    return build_pdf(
        [
            ["Page 1 of 2", "Analysis", BODY, BODY, BODY],
            ["Page 2 of 2 XYZ99FA001", "Probable Cause and Findings", BODY, BODY, BODY],
        ]
    )


def test_pages_keep_their_numbers_and_text() -> None:
    pages = parse_pdf(two_page_pdf())
    assert [p.number for p in pages] == [1, 2]
    assert "Analysis" in pages[0].text
    assert "Probable Cause and Findings" in pages[1].text
    assert "Probable Cause" not in pages[0].text


def test_lines_stay_on_separate_lines() -> None:
    lines = parse_pdf(two_page_pdf())[0].text.splitlines()
    assert "Analysis" in [ln.strip() for ln in lines]


def test_encrypted_pdf_with_empty_password_is_read() -> None:
    encrypted = encrypt_pdf(two_page_pdf())
    assert PdfReader(io.BytesIO(encrypted)).is_encrypted
    assert parse_pdf(encrypted) == parse_pdf(two_page_pdf())


def test_password_protected_pdf_is_rejected_with_clear_message() -> None:
    locked = encrypt_pdf(two_page_pdf(), user_password="secret")
    with pytest.raises(ParseError, match="password-protected"):
        parse_pdf(locked)


def test_pdf_without_text_is_treated_as_scanned() -> None:
    with pytest.raises(ScannedPdfError, match="OCR is not supported"):
        parse_pdf(build_pdf([[], []]))


def test_garbage_bytes_raise_parse_error() -> None:
    with pytest.raises(ParseError):
        parse_pdf(b"this is not a pdf")


def test_parse_file_reads_pdf_from_disk(tmp_path: Path) -> None:
    path = tmp_path / "report.pdf"
    path.write_bytes(two_page_pdf())
    assert len(parse_file(path)) == 2


@pytest.mark.parametrize("suffix", [".md", ".txt", ".MD"])
def test_text_files_become_page_one(tmp_path: Path, suffix: str) -> None:
    path = tmp_path / f"notes{suffix}"
    path.write_text("# Analysis\nThe pilot reported...", encoding="utf-8")
    assert parse_file(path) == [Page(number=1, text="# Analysis\nThe pilot reported...")]


def test_unsupported_file_type_is_rejected(tmp_path: Path) -> None:
    path = tmp_path / "report.docx"
    path.write_bytes(b"x")
    with pytest.raises(UnsupportedFileError, match=r"\.docx"):
        parse_file(path)


def test_page_is_frozen() -> None:
    page = Page(number=1, text="x")
    with pytest.raises(FrozenInstanceError):
        page.text = "changed"  # type: ignore[misc]
