"""Checks on one file before it is ingested (T4, T5, D-034).

    result = check_file("report.pdf", data)
    result.code == "accepted" and result.prepared, or a rejection code and a plain message

Cheap checks come first, in this process: name, size, type. Then a separate process
(parse_worker.py) reads, cleans and chunks the file and counts its embedding texts. It is
killed when it takes too long, and it has a memory limit, no keys and no database address.
Nothing here calls a model or writes to the database.

A result never holds a stack trace, a parser message or text of a rejected file.
"""

from __future__ import annotations

import hashlib
import json
import logging
import subprocess
import sys
import time
import unicodedata
from dataclasses import asdict, dataclass, replace
from pathlib import Path, PurePosixPath
from typing import Any, Final

from app.config import Settings, get_settings
from app.guardrails.text_scan import Decision, Scan, scan_name
from app.ingestion.chunker import Chunk, Span
from app.ingestion.parser import SUPPORTED_SUFFIXES, ParseError
from app.ingestion.pipeline import PreparedFile, check_meta
from app.ingestion.store import DocumentMeta, NewDocument

log = logging.getLogger("ntsb.guard")

BACKEND_DIR = Path(__file__).resolve().parents[2]
MAX_NAME_CHARS = 100
KILL_MARGIN_S = 0.5  # killed this much early, so that the whole check ends within the limit

ACCEPTED: Final = "accepted"
MESSAGES: Final = {
    "file_too_large": "The file is too large (limit: {bytes_mb:g} MB).",
    "too_many_pages": "The file has too many pages (limit: {max_pages}).",
    "too_much_text": "The file has too much text (limit: {max_chars:,} characters).",
    "too_many_texts": "The file needs too many search passages (limit: {max_texts}).",
    "unsupported_type": "This file type is not supported. Use .pdf, .md or .txt.",
    "type_mismatch": "The content of the file does not match its file type.",
    "empty_file": "The file is empty.",
    "bad_encoding": "The text file is not valid UTF-8. Please save it as UTF-8.",
    "unreadable_file": "The file could not be read. It may be damaged.",
    "password_protected": "The PDF is password-protected. Please use an unlocked copy.",
    "no_text": "The file has almost no text. It may be a scan, which is not supported.",
    "parse_timeout": "The file took too long to read.",
    "suspicious_content": "The file contains instructions for an AI system, so it is not accepted.",
}


@dataclass(frozen=True, slots=True)
class FileLimits:
    max_bytes: int
    max_pages: int
    max_chars: int
    max_texts: int
    timeout_s: float
    memory_mb: int

    @classmethod
    def from_settings(cls, s: Settings) -> FileLimits:
        return cls(
            s.upload_max_bytes, s.upload_max_pages, s.upload_max_chars,
            s.upload_max_embedding_texts, s.upload_parse_timeout_s, s.upload_parse_memory_mb,
        )  # fmt: skip


@dataclass(frozen=True, slots=True)
class FileResult:
    code: str
    message: str
    name: str  # the safe name
    seconds: float
    prepared: PreparedFile | None = None  # only when accepted
    embedding_texts: int | None = None  # only when accepted
    # The text scan (T2): "accept", "warn_weak" or "reject_clear", and the names of the rules
    # that fired in the text or the file name. None: rejected before the text was scanned.
    decision: Decision | None = None
    rules: tuple[str, ...] = ()

    @property
    def warnings(self) -> int:
        return len(self.rules) if self.decision == "warn_weak" else 0


# ---------------------------------------------------------------- cheap checks


def safe_name(name: str) -> str:
    """The last part of the name, without characters that hide or break something.

    The name is only shown, stored as the title and used for its extension; no file is
    ever opened by it. An ordinary name does not change.
    """
    last = name.replace("\\", "/").rsplit("/", 1)[-1]
    # Control characters (NUL too), line separators, half characters, and the invisible
    # marks that reverse the reading direction ("exe.pdf" shown for "fdp.exe").
    last = "".join(
        c
        for c in last
        if unicodedata.category(c) not in {"Cc", "Zl", "Zp", "Cs"}
        and unicodedata.bidirectional(c)
        not in {"LRE", "RLE", "LRO", "RLO", "PDF", "LRI", "RLI", "FSI", "PDI"}
    ).strip()
    if last in {"", ".", ".."}:
        return "file"
    if len(last) > MAX_NAME_CHARS:
        suffix = PurePosixPath(last).suffix
        suffix = suffix if len(suffix) <= 10 else ""
        last = last[: MAX_NAME_CHARS - len(suffix)] + suffix
    return last


_BINARY_STARTS = (b"%PDF-", b"\x89PNG", b"\xff\xd8\xff", b"GIF8", b"PK\x03\x04", b"MZ", b"\x7fELF")
_UTF16_STARTS = (b"\xff\xfe", b"\xfe\xff")


def type_problem(name: str, data: bytes) -> str | None:
    """The extension decides what the file claims to be; the content must agree."""
    suffix = PurePosixPath(name).suffix.lower()
    if suffix not in SUPPORTED_SUFFIXES:
        return "unsupported_type"
    if not data:
        return "empty_file"
    if suffix == ".pdf":
        return None if data.startswith(b"%PDF-") else "type_mismatch"
    if data.startswith(_UTF16_STARTS):
        return "bad_encoding"  # real text, only saved in another encoding
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        binary = data.startswith(_BINARY_STARTS) or b"\0" in data
        return "type_mismatch" if binary else "bad_encoding"
    if data.startswith(b"%PDF-") or "\0" in text:
        return "type_mismatch"
    return None if text.strip() else "empty_file"


# ---------------------------------------------------------------- the separate process


def _run_worker(name: str, data: bytes, limits: FileLimits, mode: str) -> dict[str, Any]:
    """The worker's answer, or {"code": ...} when it was killed or died."""
    head = json.dumps({"name": name, "mode": mode, "limits": asdict(limits)}).encode() + b"\n"
    try:
        done = subprocess.run(
            [sys.executable, "-P", "-m", "app.guardrails.parse_worker"],
            input=head + data,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,  # it can hold text of the file
            timeout=max(
                0.1, limits.timeout_s - KILL_MARGIN_S
            ),  # run() kills the process and waits for its end
            cwd="/",  # not here: backend/.env must not be found
            env={"PYTHONPATH": str(BACKEND_DIR), "PYTHONDONTWRITEBYTECODE": "1"},
            check=False,
        )
    except subprocess.TimeoutExpired:
        return {"code": "parse_timeout", "detail": "killed"}
    try:
        answer = json.loads(done.stdout)
    except ValueError:
        answer = None
    if done.returncode != 0 or not isinstance(answer, dict):
        return {"code": "unreadable_file", "detail": f"exit {done.returncode}"}
    return answer


def _chunk(c: dict[str, Any]) -> Chunk:
    return Chunk(**{**c, "spans": tuple(Span(**s) for s in c["spans"])})


def _worst(name: Scan, text: dict[str, Any] | None) -> Scan:
    if text is None:
        return name
    rules = (*(f"name:{r}" for r in name.rules), *text["rules"])
    decision: Decision = text["decision"]
    return Scan(decision if decision != "accept" else name.decision, rules)


def check_file(name: str, data: bytes, settings: Settings | None = None) -> FileResult:
    """Every check. Never raises for a bad file."""
    start = time.perf_counter()
    settings = settings or get_settings()
    limits, name = FileLimits.from_settings(settings), safe_name(name)
    answer: dict[str, Any] = {}
    found = scan_name(PurePosixPath(name).stem)  # the name becomes the title (T2)
    if len(data) > limits.max_bytes:
        code = "file_too_large"
    elif problem := type_problem(name, data):
        code = problem
    elif found.decision == "reject_clear":
        code = "suspicious_content"
    else:
        answer = _run_worker(name, data, limits, settings.embed_input)
        code = answer["code"]
        found = _worst(found, answer.get("scan"))

    prepared = None
    if code == ACCEPTED:
        doc = NewDocument(
            title=answer["title"],
            content_hash=hashlib.sha256(data).hexdigest(),
            page_count=answer["pages"],
            accident_number=answer["accident_number"],
        )
        chunks = {k: [_chunk(c) for c in v] for k, v in answer["chunks"].items()}
        prepared = PreparedFile(Path(name), doc, chunks)
        message = ""
    else:
        message = MESSAGES[code].format(bytes_mb=limits.max_bytes / 1e6, **asdict(limits))
    seconds = time.perf_counter() - start
    decision = found.decision if code in {ACCEPTED, "suspicious_content"} else None
    event = {"event": "file_checked", "name": name, "bytes": len(data), "code": code,
             "detail": answer.get("detail"), "scan": decision, "rules": found.rules,
             "seconds": round(seconds, 2)}  # fmt: skip
    log.info(json.dumps(event))
    return FileResult(code, message, name, seconds, prepared, answer.get("texts"),
                      decision, found.rules if decision else ())  # fmt: skip


def guarded_prepare(path: Path, data: bytes, meta: DocumentMeta | None = None) -> PreparedFile:
    """prepare_file() behind the guard, for the ingest command. Raises ParseError."""
    if meta is not None:
        check_meta(path, meta)
        if scan_name(meta.title).decision == "reject_clear":
            raise ParseError("The title contains instructions for an AI. [suspicious_content]")
    result = check_file(path.name, data)
    if result.prepared is None:
        raise ParseError(f"{result.message} [{result.code}]")
    if result.warnings:
        print(f"{result.name}: WARNING, may contain instructions for an AI: {result.rules}")
    doc = result.prepared.doc
    if meta is not None:
        doc = replace(doc, title=meta.title, source_url=meta.source_url or None)
    return replace(result.prepared, path=path, doc=doc)
