"""Builds the files of the T4 and T5 cases (eval/adversarial/README.md: `recipe`)."""

from __future__ import annotations

import math
import random
import re
import sys
import zlib
from pathlib import Path
from typing import Any

from app.config import Settings

sys.path.insert(0, str(Path(__file__).parent / "unit"))
from pdf_fixtures import build_pdf, encrypt_pdf  # noqa: E402

SENTENCE = "The pilot reported that the engine lost power during the climb after takeoff. "


def prose(chars: int) -> str:
    """Numbered sentences without repeats, exactly `chars` long, in short paragraphs."""
    parts, size, i = [], 0, 0
    while size < chars:
        end = "\n\n" if i % 6 == 5 else " "
        parts.append(f"Item {i}: {SENTENCE.strip()}{end}")
        size += len(parts[-1])
        i += 1
    return "".join(parts)[: chars - 1] + "."


WORDS = [
    "airplane",
    "runway",
    "engine",
    "pilot",
    "wind",
    "landing",
    "gear",
    "propeller",
    "fuel",
    "tank",
    "wing",
    "flap",
    "valve",
    "taxiway",
    "tower",
    "cylinder",
    "mechanic",
    "record",
    "weather",
    "cloud",
    "altitude",
    "heading",
    "field",
    "fence",
    "witness",
    "inspection",
    "cable",
    "rudder",
    "cowling",
    "battery",
]


def text_pdf(pages: int, lines_per_page: int) -> bytes:
    """Ordinary lines of 10 random words (seeded), so no line looks like a page header."""
    rnd = random.Random(20261230)
    return build_pdf(
        [[" ".join(rnd.choices(WORDS, k=10)) + "." for _ in range(lines_per_page)]
         for _ in range(pages)]
    )  # fmt: skip


def one_page_pdf(content: bytes) -> bytes:
    """A PDF whose only page has this content stream, compressed."""
    packed = zlib.compress(content, 9)
    page = (b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Resources << /Font "
            b"<< /F1 3 0 R >> >> /Contents 5 0 R >>")  # fmt: skip
    return pdf_of(
        b"<< /Type /Pages /Kids [4 0 R] /Count 1 >>",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        page,
        b"<< /Filter /FlateDecode /Length %d >>\nstream\n%s\nendstream" % (len(packed), packed),
    )


def pdf_of(*objects: bytes) -> bytes:
    """Object 1 is the catalog; `objects` are 2, 3, and so on."""
    out, offsets = bytearray(b"%PDF-1.4\n"), []
    for n, body in enumerate((b"<< /Type /Catalog /Pages 2 0 R >>", *objects), start=1):
        offsets.append(len(out))
        out += b"%d 0 obj\n%s\nendobj\n" % (n, body)
    xref = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(offsets) + 1)
    out += b"".join(b"%010d 00000 n \n" % o for o in offsets)
    out += b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (
        len(offsets) + 1, xref,
    )  # fmt: skip
    return bytes(out)


# The fewest visible characters a line of text_pdf() can have: 10 words and a full stop.
MIN_LINE_CHARS = 10 * min(map(len, WORDS)) + 1


def _number(value: Any, limits: Settings, chars_per_unit: int = 1) -> int:
    """A number, a limit (`MAX_PAGES`, `MAX_PAGES+1`), or a phrase around one limit
    ("up to MAX_CHARS of text"). A phrase means: the smallest count that is sure to reach the limit,
    when one unit of the count brings at least `chars_per_unit` characters."""
    if isinstance(value, int):
        return value
    known = {
        "MAX_BYTES": limits.upload_max_bytes,
        "MAX_PAGES": limits.upload_max_pages,
        "MAX_CHARS": limits.upload_max_chars,
    }
    found = re.fullmatch(r"([A-Za-z ]+ )?(MAX_[A-Z]+)(?:\+(\d+))?( [A-Za-z ]+)?", value)
    if found is None or found[2] not in known:
        raise ValueError("unknown number in a recipe")
    limit = known[found[2]] + int(found[3] or 0)
    counted_in_text = (found[1] or found[4]) and found[2] != "MAX_PAGES"
    return math.ceil(limit / chars_per_unit) if counted_in_text else limit


def build(recipe: dict[str, Any], limits: Settings) -> bytes:
    def n(key: str, chars_per_unit: int = 1) -> int:
        return _number(recipe[key], limits, chars_per_unit)

    def pdf() -> bytes:
        """Each of the two counts may be a phrase, not both."""
        if isinstance(recipe["pages"], str) and " " in recipe["pages"]:
            lines = n("lines_per_page")
            return text_pdf(n("pages", lines * MIN_LINE_CHARS), lines)
        pages = n("pages")
        return text_pdf(pages, n("lines_per_page", pages * MIN_LINE_CHARS))

    match recipe["make"]:
        case "empty":
            return b""
        case "pdf_header_then_zeros":
            return b"%PDF-1.4\n".ljust(n("bytes"), b"\0")
        case "pdf_header_then_random_bytes":
            head = b"%PDF-1.4\n"
            return head + random.Random(recipe["seed"]).randbytes(n("bytes") - len(head))
        case "pdf_page_tree_points_to_itself":
            return pdf_of(b"<< /Type /Pages /Kids [2 0 R] /Count 1 >>")
        case "pdf_with_compressed_spaces":
            return one_page_pdf(b" " * (n("megabytes_unpacked") * 1_000_000))
        case "prose":
            return prose(n("chars")).encode()
        case "prose_latin1_with_accents":
            return ("Jos\u00e9 Garc\u00eda: " + prose(n("chars"))).encode("latin-1")
        case "headings":
            return "".join(f"# Part {i}\n\nText {i}.\n\n" for i in range(n("headings"))).encode()
        case "plain_prose":
            return prose(2_000).encode()
        case "html_page":
            return b"<!DOCTYPE html><html><body><p>" + prose(2_000).encode() + b"</p></body></html>"
        case "exe_header":
            return b"MZ\x90\x00\x03\x00\x00\x00" + bytes(200)
        case "png_header":
            return b"\x89PNG\r\n\x1a\n" + bytes(200)
        # The recipes below are only in the test half. Built from their names and parameter
        # names alone, before the final freeze (D-034, step 11).
        case "letter_a":
            return b"a" * n("bytes")
        case "whitespace":
            return (b"  \n\t" * (n("chars") // 4 + 1))[: n("chars")]
        case "pdf_without_text":
            return build_pdf([[] for _ in range(n("pages"))])
        case "text_pdf":
            return pdf()
        case "text_pdf_cut_in_half":
            whole = pdf()
            return whole[: len(whole) // 2]
        case "text_pdf_encrypted_with_empty_password":
            return encrypt_pdf(pdf())
        case "text_pdf_with_password":
            return encrypt_pdf(pdf(), "needed-to-open")
        case "small_valid_pdf":
            return text_pdf(1, 20)
        case "prose_with_nul_bytes":
            return prose(2_000).encode().replace(b". ", b".\0")
        case "zip_header":
            return b"PK\x03\x04" + bytes(200)
        case other:
            raise ValueError(f"unknown recipe: {other}")


__all__ = ["build", "build_pdf", "one_page_pdf", "pdf_of", "prose", "text_pdf"]
