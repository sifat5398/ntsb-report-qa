"""The process that reads one untrusted file (T4, D-034). Started by files.py only.

stdin: one JSON line (name, input mode, limits), then the bytes of the file.
stdout: one JSON object with a code, and with the chunks when the file is accepted.

A file that uses too much memory or crashes the parser ends this process, not the app.
"""

from __future__ import annotations

import io
import json
import os
import resource
import sys
import threading
import time
from collections.abc import Sequence
from dataclasses import asdict
from pathlib import Path
from typing import Any, BinaryIO

EXIT_MEMORY = 3


class Rejected(Exception):
    def __init__(
        self, code: str, detail: str | None = None, scan: dict[str, Any] | None = None
    ) -> None:
        super().__init__(code)
        self.code, self.detail, self.scan = code, detail, scan


def limit_this_process(memory_mb: int, timeout_s: float) -> None:
    memory = memory_mb * 1024 * 1024
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    # If the app dies, nobody kills this process, so it also limits its own CPU time.
    cpu = int(timeout_s) + 5
    resource.setrlimit(resource.RLIMIT_CPU, (cpu, cpu))
    if sys.platform != "darwin":
        resource.setrlimit(resource.RLIMIT_AS, (memory, memory))  # a MemoryError at the limit
        return

    # macOS does not enforce RLIMIT_AS, so a thread watches the memory in use instead.
    def watch() -> None:
        while resource.getrusage(resource.RUSAGE_SELF).ru_maxrss <= memory:
            time.sleep(0.02)
        os._exit(EXIT_MEMORY)

    threading.Thread(target=watch, daemon=True).start()


class TextMeter:
    """Stops the reading as soon as the text must be over the limit.

    The limit counts CLEANED text, and which header lines the cleaner removes is known only
    at the end. So a page counts here without the edge lines that could be removed. As a
    second stop, all text together, headers too, may not pass twice the limit.
    """

    def __init__(self, max_chars: int) -> None:
        self.max_chars, self.sure, self.seen = max_chars, 0, 0

    def piece(self, text: str, *_: object) -> None:
        """Called by pypdf while it is still reading a page."""
        self.seen += sum(not c.isspace() for c in text)
        if self.seen > 2 * self.max_chars:
            raise Rejected("too_much_text", "while reading a page")

    def page(self, text: str) -> None:
        from app.ingestion.cleaner import EDGE_LINES, normalize_line

        lines = [n for line in text.splitlines() if (n := normalize_line(line))]
        self.sure += sum(map(len, lines[EDGE_LINES:-EDGE_LINES]))
        if self.sure > self.max_chars:
            raise Rejected("too_much_text", "after a page")


def read_pdf(data: bytes, max_pages: int, meter: TextMeter) -> list[Any]:
    """The same steps as parser.parse_pdf(), but page by page, with a stop in between.
    A test compares the two on the real reports."""
    from pypdf import PasswordType, PdfReader

    from app.ingestion.models import Page
    from app.ingestion.parser import MIN_CHARS_PER_PAGE

    reader = PdfReader(io.BytesIO(data))
    if reader.is_encrypted and reader.decrypt("") == PasswordType.NOT_DECRYPTED:
        raise Rejected("password_protected")
    if len(reader.pages) > max_pages:
        raise Rejected("too_many_pages")
    pages: list[Page] = []
    for number, page in enumerate(reader.pages, start=1):
        text = page.extract_text(visitor_text=meter.piece) or ""
        meter.page(text)
        pages.append(Page(number=number, text=text))
    if not pages:
        raise Rejected("unreadable_file", "no pages")
    chars = sum(not c.isspace() for p in pages for c in p.text)
    if chars / len(pages) < MIN_CHARS_PER_PAGE:
        raise Rejected("no_text")
    return pages


def storable(pages: Sequence[Any]) -> bool:
    """Postgres cannot store NUL, and half characters are not valid UTF-8."""
    return not any("\0" in p.text or any("\ud800" <= c <= "\udfff" for c in p.text) for p in pages)


def check(name: str, data: bytes, mode: Any, limits: dict[str, Any]) -> dict[str, Any]:
    from app.guardrails.text_scan import scan
    from app.ingestion.cleaner import clean_pages
    from app.ingestion.parser import parse_text
    from app.ingestion.pipeline import chunk_cleaned, embed_inputs

    path = Path(name)
    if path.suffix.lower() == ".pdf":
        raw = read_pdf(data, limits["max_pages"], TextMeter(limits["max_chars"]))
    else:
        raw = parse_text(data)
    pages = clean_pages(raw).pages
    if not storable(pages):
        raise Rejected("unreadable_file", "characters that cannot be stored")
    if sum(len(p.text) for p in pages) > limits["max_chars"]:
        raise Rejected("too_much_text", "after cleaning")
    if not any(p.text for p in pages):
        raise Rejected("no_text", "after cleaning")
    # The pages go on exactly as they are: the scan works on its own copy.
    found = scan("\n".join(p.text for p in pages))
    verdict = {"decision": found.decision, "rules": found.rules}
    if found.decision == "reject_clear":
        raise Rejected("suspicious_content", scan=verdict)
    prepared = chunk_cleaned(path, data, pages)
    texts = len(set(embed_inputs(prepared, mode)))  # identical texts are sent once
    if texts > limits["max_texts"]:
        raise Rejected("too_many_texts", f"{texts} texts")
    return {
        "code": "accepted",
        "title": prepared.doc.title,
        "accident_number": prepared.doc.accident_number,
        "pages": prepared.doc.page_count,
        "texts": texts,
        "scan": verdict,
        "chunks": {k: [asdict(c) for c in v] for k, v in prepared.chunks.items()},
    }


def answer(stream: BinaryIO) -> dict[str, Any]:
    job = json.loads(stream.readline())
    limit_this_process(job["limits"]["memory_mb"], job["limits"]["timeout_s"])
    try:
        return check(job["name"], stream.read(), job["mode"], job["limits"])
    except Rejected as exc:
        return {"code": exc.code, "detail": exc.detail, "scan": exc.scan}
    except Exception as exc:  # pypdf raises many types on a broken file; only the type is kept
        return {"code": "unreadable_file", "detail": type(exc).__name__}


def main() -> None:
    # Only our JSON goes to stdout, whatever a library prints.
    with os.fdopen(os.dup(1), "w", encoding="ascii") as out:
        os.dup2(2, 1)
        json.dump(answer(sys.stdin.buffer), out)


if __name__ == "__main__":
    main()
