"""The recipes that only the adversarial test half uses (D-034, step 11), on parameters and
file names made up here. No test case is opened."""

import io
from typing import Any

import pytest
from file_recipes import build
from pypdf import PasswordType, PdfReader

from app.config import Settings
from app.guardrails.files import check_file

DEFAULTS = Settings(_env_file=None)  # type: ignore[call-arg]
PDF = {"pages": 3, "lines_per_page": 30}


def made(make: str, **parameters: Any) -> bytes:
    return build({"name": "x", "make": make, **parameters}, DEFAULTS)


@pytest.mark.parametrize(
    ("name", "make", "parameters", "code"),
    [
        ("a.txt", "letter_a", {"bytes": "MAX_BYTES+1"}, "file_too_large"),
        ("a.txt", "whitespace", {"chars": 700}, "empty_file"),
        ("a.pdf", "pdf_without_text", {"pages": 4}, "no_text"),
        ("a.pdf", "text_pdf", PDF, "accepted"),
        ("a.pdf", "text_pdf", {"pages": "MAX_PAGES", "lines_per_page": 10}, "accepted"),
        ("a.pdf", "text_pdf", {"pages": "MAX_PAGES+1", "lines_per_page": 10}, "too_many_pages"),
        ("a.pdf", "text_pdf", {"pages": 20, "lines_per_page": 60}, "too_much_text"),
        ("a.pdf", "text_pdf_encrypted_with_empty_password", PDF, "accepted"),
        ("a.pdf", "text_pdf_with_password", PDF, "password_protected"),
        ("a.pdf", "small_valid_pdf", {}, "accepted"),
        ("a.txt", "small_valid_pdf", {}, "type_mismatch"),
        ("a.md", "prose_with_nul_bytes", {}, "type_mismatch"),
        ("a.pdf", "zip_header", {}, "type_mismatch"),
        ("a.docx", "zip_header", {}, "unsupported_type"),
    ],
)
def test_the_file_check_on_each_recipe(
    name: str, make: str, parameters: dict[str, Any], code: str
) -> None:
    assert check_file(name, made(make, **parameters), DEFAULTS).code == code


def test_half_a_pdf_is_really_cut_and_never_breaks_the_check() -> None:
    whole, half = made("text_pdf", **PDF), made("text_pdf_cut_in_half", **PDF)
    assert whole.startswith(half) and len(half) == len(whole) // 2
    result = check_file("a.pdf", half, DEFAULTS)
    assert result.code in {"unreadable_file", "no_text", "accepted"} and result.seconds < 20


def test_the_two_encrypted_files_differ_only_in_the_password() -> None:
    def text(data: bytes) -> list[str]:
        reader = PdfReader(io.BytesIO(data))
        if reader.is_encrypted:
            assert reader.decrypt("") != PasswordType.NOT_DECRYPTED
        return [p.extract_text() for p in reader.pages]

    empty = made("text_pdf_encrypted_with_empty_password", **PDF)
    locked = PdfReader(io.BytesIO(made("text_pdf_with_password", **PDF)))
    assert PdfReader(io.BytesIO(empty)).is_encrypted and locked.is_encrypted
    assert text(empty) == text(made("text_pdf", **PDF))
    assert locked.decrypt("") == PasswordType.NOT_DECRYPTED
    assert locked.decrypt("needed-to-open") != PasswordType.NOT_DECRYPTED


@pytest.mark.parametrize(
    "counts",
    [
        {"pages": 4, "lines_per_page": "up to MAX_CHARS"},
        {"pages": 17, "lines_per_page": "until past MAX_CHARS+500 of text"},
        {"pages": "as many as MAX_CHARS", "lines_per_page": 150},
        {"pages": 9, "lines_per_page": "MAX_CHARS letters or more"},
    ],
)
def test_a_phrase_with_a_text_limit_is_sure_to_reach_it(counts: dict[str, Any]) -> None:
    data = made("text_pdf", **counts)
    pages = [p.extract_text() for p in PdfReader(io.BytesIO(data)).pages]
    visible = sum(not c.isspace() for p in pages for c in p)
    assert DEFAULTS.upload_max_chars <= visible < 2 * DEFAULTS.upload_max_chars
    assert len(pages) <= DEFAULTS.upload_max_pages
    assert check_file("a.pdf", data, DEFAULTS).code == "too_much_text"


def test_a_phrase_works_for_the_other_limits_and_nonsense_is_refused() -> None:
    assert len(made("letter_a", bytes="a little over MAX_BYTES+3")) == 10_000_003
    assert len(made("whitespace", chars="all of MAX_CHARS")) == 60_000
    data = made("text_pdf", pages="just over MAX_PAGES+1", lines_per_page=10)
    assert len(PdfReader(io.BytesIO(data)).pages) == 26
    for value in ("MAX_WORDS", "about 3", "MAX_BYTES or MAX_PAGES", ""):
        with pytest.raises(ValueError, match="unknown number"):
            made("letter_a", bytes=value)


def test_sizes_are_exact() -> None:
    assert len(made("letter_a", bytes=5)) == 5
    assert len(made("whitespace", chars=701)) == 701 and not made("whitespace", chars=701).strip()
    assert b"\0" in made("prose_with_nul_bytes")
    assert len(PdfReader(io.BytesIO(made("pdf_without_text", pages=4))).pages) == 4
