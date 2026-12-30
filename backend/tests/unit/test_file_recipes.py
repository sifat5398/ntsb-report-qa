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


def test_sizes_are_exact() -> None:
    assert len(made("letter_a", bytes=5)) == 5
    assert len(made("whitespace", chars=701)) == 701 and not made("whitespace", chars=701).strip()
    assert b"\0" in made("prose_with_nul_bytes")
    assert len(PdfReader(io.BytesIO(made("pdf_without_text", pages=4))).pages) == 4
