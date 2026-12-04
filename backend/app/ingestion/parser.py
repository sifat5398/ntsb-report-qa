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

SUPPORTED_SUFFIXES = {".pdf", ".md", ".txt"}


class ParseError(Exception):
    """The file could not be turned into text. The message is safe to show to users."""


class ScannedPdfError(ParseError):
    """The PDF has (almost) no extractable text, probably a scan. We do not OCR."""


class UnsupportedFileError(ParseError):
    """File type is not PDF, Markdown or plain text."""


def parse_pdf(source: bytes | Path) -> list[Page]:
    """Extract text per page. Raises ParseError subclasses with plain messages."""
    stream = io.BytesIO(source) if isinstance(source, bytes) else source
    try:
        reader = PdfReader(stream)
        if reader.is_encrypted and reader.decrypt("") == PasswordType.NOT_DECRYPTED:
            raise ParseError("This PDF is password-protected. Please upload an unlocked copy.")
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


def parse_text(text: str) -> list[Page]:
    """Markdown and plain text have no pages, so the whole file is page 1."""
    return [Page(number=1, text=text)]


def parse_file(path: Path) -> list[Page]:
    suffix = path.suffix.lower()
    if suffix == ".pdf":
        return parse_pdf(path)
    if suffix in {".md", ".txt"}:
        return parse_text(path.read_text(encoding="utf-8"))
    raise UnsupportedFileError(
        f"Unsupported file type '{suffix}'. Use one of: {sorted(SUPPORTED_SUFFIXES)}."
    )
