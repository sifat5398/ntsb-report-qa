"""Turn an uploaded file into a list of pages of raw text.

PDFs are read with pypdf (see DECISIONS.md D-014 for why not pdfplumber).
NTSB PDFs are AES-encrypted with an empty user password; pypdf needs the
`cryptography` package to decrypt them.
"""

from __future__ import annotations

import io
from pathlib import Path

from pypdf import PasswordType, PdfReader
from pypdf.errors import PdfReadError

from app.ingestion.models import Page

# Below this many non-whitespace characters per page (on average) we treat the
# PDF as scanned images. Real NTSB reports measured ~1,600 per page (D-014).
MIN_CHARS_PER_PAGE = 200

# Real NTSB general-aviation reports are 9-16 pages; 200 leaves room for long
# major-investigation reports while stopping abuse. Final limits: Phase 9.
DEFAULT_MAX_PAGES = 200

SUPPORTED_SUFFIXES = {".pdf", ".md", ".txt"}


class ParseError(Exception):
    """The file could not be turned into text. The message is safe to show to users."""


class ScannedPdfError(ParseError):
    """The PDF has (almost) no extractable text, probably a scan. We do not OCR."""


class UnsupportedFileError(ParseError):
    """File type is not PDF, Markdown or plain text."""


def parse_pdf(source: bytes | Path, max_pages: int = DEFAULT_MAX_PAGES) -> list[Page]:
    """Extract text per page. Raises ParseError subclasses with plain messages.

    The page count is checked BEFORE any text is extracted, so a huge PDF is
    rejected cheaply.
    """
    stream = io.BytesIO(source) if isinstance(source, bytes) else source
    try:
        reader = PdfReader(stream)
        if reader.is_encrypted and reader.decrypt("") == PasswordType.NOT_DECRYPTED:
            raise ParseError("This PDF is password-protected. Please upload an unlocked copy.")
        page_count = len(reader.pages)
        if page_count > max_pages:
            raise ParseError(
                f"This PDF has {page_count} pages. The limit is {max_pages} pages per file."
            )
        pages = [
            Page(number=i, text=page.extract_text() or "")
            for i, page in enumerate(reader.pages, start=1)
        ]
    except PdfReadError as exc:
        raise ParseError(f"Could not read this PDF: {exc}") from exc

    if not pages:
        raise ParseError("This PDF has no pages.")
    chars = sum(not c.isspace() for p in pages for c in p.text)
    if chars / len(pages) < MIN_CHARS_PER_PAGE:
        raise ScannedPdfError(
            "This PDF has almost no text (it may be a scanned image). OCR is not supported."
        )
    return pages


def parse_text(source: bytes | str) -> list[Page]:
    """Markdown and plain text have no pages, so the whole file is page 1.

    Bytes must be UTF-8 (a leading byte-order mark is allowed and dropped).
    """
    if isinstance(source, bytes):
        try:
            text = source.decode("utf-8-sig")
        except UnicodeDecodeError as exc:
            raise ParseError(
                "This text file is not valid UTF-8. Please save it as UTF-8 and upload again."
            ) from exc
    else:
        text = source
    if not text.strip():
        raise ParseError("This text file is empty.")
    return [Page(number=1, text=text)]


def parse_file(path: Path, max_pages: int = DEFAULT_MAX_PAGES) -> list[Page]:
    suffix = path.suffix.lower()
    if suffix == ".pdf":
        return parse_pdf(path, max_pages=max_pages)
    if suffix in {".md", ".txt"}:
        return parse_text(path.read_bytes())
    raise UnsupportedFileError(
        f"Unsupported file type '{suffix}'. Use one of: {sorted(SUPPORTED_SUFFIXES)}."
    )
