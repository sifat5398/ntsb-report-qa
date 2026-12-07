"""What we measure in a downloaded PDF before accepting it (D-026). No network.

Uses the same parser, cleaner and chunker as the ingest, so "has a Probable
Cause section" means exactly what retrieval and the golden set will see.
"""

from __future__ import annotations

import hashlib
import io
import re
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal

from pypdf import PasswordType, PdfReader

from app.ingestion.chunker import SMALL, chunk_pages
from app.ingestion.cleaner import clean_pages
from app.ingestion.models import Page
from app.ingestion.parser import ParseError, parse_pdf

Era = Literal["old_caps", "new_template"]
ERAS: tuple[Era, ...] = ("old_caps", "new_template")
# Measured on the 5 samples: old 6/16 and 8/19 headings in CAPS; new 1/14, 0/11, 0/18.
OLD_FORMAT_MIN_CAPS_SHARE = 0.25
PREVIEW_LINES = 15
# Two-aircraft reports tag each aircraft: "Registration: N193AZ (A1); N221EL (A2)" on page 1
# and "Aircraft and Owner/Operator Information (A2)" later (CEN23FA333). One aircraft: no tag.
AIRCRAFT_TAG = re.compile(r"\(A(\d{1,2})\)")
HEADING_TAG = re.compile(r"Information\s*\(A(\d{1,2})\)")


@dataclass(frozen=True, slots=True)
class PdfFacts:
    sha256: str
    bytes: int
    page_count: int
    era: Era
    caps_share: float  # share of section headings written in ALL CAPS
    has_probable_cause: bool
    aircraft_count: int  # from the (A1)/(A2) tags in the text; 1 when untagged
    first_lines: tuple[str, ...]  # first non-empty lines of the cleaned text, for review


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def page_count(data: bytes) -> int:
    """Pages in the file, opened the same way as the parser (NTSB PDFs are AES-encrypted)."""
    reader = PdfReader(io.BytesIO(data))
    if reader.is_encrypted and reader.decrypt("") == PasswordType.NOT_DECRYPTED:
        raise ParseError("This PDF is password-protected")
    return len(reader.pages)


def count_aircraft(text: str) -> int:
    tags = set(HEADING_TAG.findall(text))
    for line in text.splitlines():
        if "Registration:" in line:
            tags.update(AIRCRAFT_TAG.findall(line.split("Registration:", 1)[1]))
    return max(len({int(n) for n in tags}), 1)


def inspect_pdf(data: bytes) -> PdfFacts:
    """Raises ParseError when the PDF has no usable text (scanned, encrypted, broken)."""
    return inspect_pages(parse_pdf(data), sha256_bytes(data), len(data))


def inspect_pages(raw: Sequence[Page], sha256: str, size: int) -> PdfFacts:
    pages = clean_pages(list(raw)).pages
    if not pages:
        raise ParseError("No text left after cleaning")
    sections = list(dict.fromkeys(c.section for c in chunk_pages(pages, SMALL) if c.section))
    caps = sum(1 for s in sections if s.isupper())
    share = caps / len(sections) if sections else 0.0
    lines = [ln.strip() for p in pages for ln in p.text.splitlines() if ln.strip()]
    return PdfFacts(
        sha256=sha256,
        bytes=size,
        page_count=len(raw),
        era="old_caps" if share >= OLD_FORMAT_MIN_CAPS_SHARE else "new_template",
        caps_share=round(share, 3),
        has_probable_cause=any("probable cause" in s.lower() for s in sections),
        aircraft_count=count_aircraft("\n".join(p.text for p in pages)),
        first_lines=tuple(lines[:PREVIEW_LINES]),
    )
