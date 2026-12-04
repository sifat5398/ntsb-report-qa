import io
from dataclasses import FrozenInstanceError
from pathlib import Path

import pytest
from pdf_fixtures import build_pdf, encrypt_pdf
from pypdf import PageObject, PdfReader

from app.ingestion.models import Page
from app.ingestion.parser import (
    ParseError,
    ScannedPdfError,
    UnsupportedFileError,
    parse_file,
    parse_pdf,
    parse_text,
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


# --- hardening: encoding, empty files, page limit ----------------------------


def test_text_file_that_is_not_utf8_raises_parse_error(tmp_path: Path) -> None:
    path = tmp_path / "notes.txt"
    path.write_bytes("Pilot’s report".encode("cp1252"))  # 0x92 is invalid UTF-8
    with pytest.raises(ParseError, match="not valid UTF-8"):
        parse_file(path)


def test_utf8_byte_order_mark_is_dropped() -> None:
    assert parse_text("﻿Analysis".encode()) == [Page(number=1, text="Analysis")]


@pytest.mark.parametrize("content", [b"", b"   \n\t \n", "  \n".encode("utf-8-sig")])
def test_empty_or_whitespace_text_file_is_rejected(tmp_path: Path, content: bytes) -> None:
    path = tmp_path / "empty.md"
    path.write_bytes(content)
    with pytest.raises(ParseError, match="empty"):
        parse_file(path)


def test_pdf_over_page_limit_is_rejected() -> None:
    with pytest.raises(ParseError, match="has 2 pages. The limit is 1"):
        parse_pdf(two_page_pdf(), max_pages=1)


def test_page_limit_is_checked_before_text_extraction(monkeypatch: pytest.MonkeyPatch) -> None:
    def explode(*args: object, **kwargs: object) -> str:
        raise AssertionError("extract_text must not run when the page limit is exceeded")

    monkeypatch.setattr(PageObject, "extract_text", explode)
    with pytest.raises(ParseError, match="limit is 1 pages"):
        parse_pdf(two_page_pdf(), max_pages=1)


def test_pdf_at_page_limit_is_accepted() -> None:
    assert len(parse_pdf(two_page_pdf(), max_pages=2)) == 2


def test_parse_file_passes_page_limit(tmp_path: Path) -> None:
    path = tmp_path / "report.pdf"
    path.write_bytes(two_page_pdf())
    with pytest.raises(ParseError, match="limit is 1 pages"):
        parse_file(path, max_pages=1)
