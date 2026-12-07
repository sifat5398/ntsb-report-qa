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
from datetime import date, datetime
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
# Two layouts for reports with 2+ aircraft:
# - tagged (CEN23FA333): "Registration: N193AZ (A1); N221EL (A2)" on page 1 and
#   "Aircraft and Owner/Operator Information (A2)" later;
# - one full report copy per aircraft, no tags (LAX08FA265, DCA12CA021): each copy has
#   its own "Aircraft Make: Cessna Registration: N758NH" line.
# The count is the larger of the two signals; one aircraft has no tag and one registration.
AIRCRAFT_TAG = re.compile(r"\(A(\d{1,2})\)")
HEADING_TAG = re.compile(r"Information\s*\(A(\d{1,2})\)")
MAKE_REGISTRATION = re.compile(r"Aircraft Make:.*?Registration:\s*(\S+)")


HEADER_FIELDS = {
    "location": re.compile(r"Location:\s*(.+?)\s+Accident Number:"),
    "accident_number": re.compile(r"Accident Number:\s*([A-Z0-9]+)"),
    "date": re.compile(r"Date & Time:\s*([A-Z][a-z]+ \d{1,2}, \d{4})"),
    "registration": re.compile(r"Registration:\s*(.+?)\s*$", re.MULTILINE),
    "aircraft": re.compile(r"Aircraft:\s*(.+?)\s+Aircraft Damage:"),
    "injuries": re.compile(r"Injuries:\s*(.+?)\s*$", re.MULTILINE),
}


@dataclass(frozen=True, slots=True)
class ReportHeader:
    """The page-1 block every final report starts with (old and new format alike)."""

    accident_number: str
    event_date: date
    title: str  # "Cessna 208, N97HA, Fairbanks, Alaska"
    fatal: bool  # "Injuries: 1 Fatal" (any aircraft)


def parse_header(text: str) -> ReportHeader | None:
    found = {k: rx.search(text) for k, rx in HEADER_FIELDS.items()}
    values = {k: " ".join(m.group(1).split()) for k, m in found.items() if m}
    if not {"accident_number", "date", "injuries"} <= values.keys():
        return None
    try:
        when = datetime.strptime(values["date"], "%B %d, %Y").date()
    except ValueError:
        return None
    parts = (values.get(k, "") for k in ("aircraft", "registration", "location"))
    return ReportHeader(
        accident_number=values["accident_number"],
        event_date=when,
        title=", ".join(p for p in parts if p),
        fatal="Fatal" in values["injuries"],
    )


@dataclass(frozen=True, slots=True)
class PdfFacts:
    sha256: str
    bytes: int
    page_count: int
    era: Era
    caps_share: float  # share of section headings written in ALL CAPS
    has_probable_cause: bool
    aircraft_count: int  # from the (A1)/(A2) tags in the text; 1 when untagged
    header: ReportHeader | None  # None when page 1 has no standard header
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
    registrations = set(MAKE_REGISTRATION.findall(text))
    return max(len({int(n) for n in tags}), len(registrations), 1)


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
        header=parse_header(raw[0].text) if raw else None,
        first_lines=tuple(lines[:PREVIEW_LINES]),
    )
