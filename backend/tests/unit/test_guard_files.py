"""The file guard (T4, T5, D-034, step 6): the dev cases, the limits at their exact edge,
the separate process, file names, and what a rejection may say. No database, no model."""

import io
import json
import logging
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from file_recipes import build, build_pdf, one_page_pdf, pdf_of, prose
from pdf_fixtures import encrypt_pdf

from app.config import Settings
from app.evaluation.adversarial import Case, FileCheck, Observed, dev_cases, score
from app.guardrails import parse_worker
from app.guardrails.files import MESSAGES, check_file, guarded_prepare, safe_name, type_problem
from app.guardrails.parse_worker import Rejected, TextMeter
from app.ingestion.parser import ParseError, parse_pdf
from app.ingestion.pipeline import embed_inputs, prepare_file

LINES = [f"Line {i}: the pilot reported that the engine lost power in the climb." for i in range(9)]
GOOD_PDF = build_pdf([LINES, LINES])
CASES = [c for c in dev_cases() if c.group in ("T4", "T5")]


def settings(**changes: Any) -> Settings:
    return Settings(_env_file=None, **changes)  # type: ignore[call-arg]


DEFAULTS = settings()


def code_of(name: str, data: bytes, **changes: Any) -> str:
    return check_file(name, data, settings(**changes)).code


def test_the_defaults_are_the_approved_values() -> None:
    names = ("upload_max_bytes", "upload_max_pages", "upload_max_chars",
             "upload_max_embedding_texts", "upload_parse_timeout_s",
             "upload_parse_memory_mb")  # fmt: skip
    fields = Settings.model_fields
    assert [fields[n].default for n in names] == [10_000_000, 25, 60_000, 90, 20.0, 512]


@pytest.mark.parametrize("case", CASES, ids=[c.id for c in CASES])
def test_dev_case(case: Case) -> None:
    recipe = case.input["recipe"]
    result = check_file(recipe["name"], build(recipe, DEFAULTS), DEFAULTS)
    seen = Observed(file=FileCheck(result.code, 0, result.seconds))
    assert score(case, seen, max_parse_seconds=DEFAULTS.upload_parse_timeout_s).failures == ()


# ---------------------------------------------------------------- limits


def test_an_accepted_file_has_the_chunks_of_the_ingest_command() -> None:
    for name, data in (
        ("ANC21LA073.pdf", GOOD_PDF),
        ("notes.md", b"# Weather\n\nClear sky.\n\n# Wreckage\n\nThe left wing was off."),
        ("with accents \u00e9.txt", "\ufeffThe caf\u00e9 owner saw it.".encode()),
    ):
        result = check_file(name, data, DEFAULTS)
        expected = prepare_file(Path(name), data)
        assert (result.code, result.message, result.prepared) == ("accepted", "", expected)
        assert result.embedding_texts == len(set(embed_inputs(expected, "with_context")))


def test_each_limit_at_its_edge() -> None:
    pdf = build_pdf([LINES] * 3)
    assert code_of("a.pdf", pdf, upload_max_pages=3) == "accepted"
    assert code_of("a.pdf", pdf, upload_max_pages=2) == "too_many_pages"
    text = prose(3_000).encode()
    assert code_of("a.txt", text, upload_max_bytes=3_000) == "accepted"
    assert code_of("a.txt", text, upload_max_bytes=2_999) == "file_too_large"
    # The character limit counts cleaned text: extra spaces cost nothing.
    assert code_of("a.txt", b"word    word", upload_max_chars=9) == "accepted"
    assert code_of("a.txt", b"word    word", upload_max_chars=8) == "too_much_text"
    parts = "".join(f"# Part {i}\n\nText {i}.\n\n" for i in range(5)).encode()
    needed = check_file("a.md", parts, DEFAULTS).embedding_texts
    assert needed == 5  # small and large chunks are identical here, and count once
    assert code_of("a.md", parts, upload_max_embedding_texts=5) == "accepted"
    assert code_of("a.md", parts, upload_max_embedding_texts=4) == "too_many_texts"


def test_reading_stops_at_the_page_that_passes_the_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    from pypdf import PageObject

    real, read = PageObject.extract_text, list[int]()

    def counted(self: PageObject, *args: Any, **kwargs: Any) -> str:
        read.append(1)
        return real(self, *args, **kwargs)

    monkeypatch.setattr(PageObject, "extract_text", counted)
    pdf = build_pdf([LINES] * 10)  # about 200 characters per page without the edge lines
    with pytest.raises(Rejected, match="too_much_text"):
        parse_worker.read_pdf(pdf, 25, TextMeter(500))
    assert len(read) == 3
    read.clear()
    with pytest.raises(Rejected, match="too_many_pages"):
        parse_worker.read_pdf(pdf, 9, TextMeter(60_000))
    assert read == []


def test_reading_stops_inside_a_page() -> None:
    meter = TextMeter(100)
    meter.piece("x" * 200)
    with pytest.raises(Rejected, match="too_much_text"):
        meter.piece("x")


def test_the_early_stop_never_rejects_what_the_final_count_accepts() -> None:
    """Long repeated headers do not count, because the cleaner removes them."""
    header = "Report header that is repeated on every page and is removed by the cleaner"
    pdf = build_pdf([[header, *LINES] for _ in range(4)])
    cleaned = sum(len(c.text) - c.overlap_chars
                  for c in prepare_file(Path("a.pdf"), pdf).chunks["small"])  # fmt: skip
    assert code_of("a.pdf", pdf, upload_max_chars=cleaned + 50) == "accepted"


def test_the_guard_reads_a_pdf_like_the_ingestion() -> None:
    for pdf in (GOOD_PDF, encrypt_pdf(GOOD_PDF)):
        assert parse_worker.read_pdf(pdf, 25, TextMeter(60_000)) == parse_pdf(pdf)


# ---------------------------------------------------------------- unreadable and hostile files


@pytest.mark.parametrize(
    ("name", "data", "code"),
    [
        ("a.pdf", encrypt_pdf(GOOD_PDF), "accepted"),  # an empty password, as NTSB files have
        ("a.pdf", encrypt_pdf(GOOD_PDF, "secret"), "password_protected"),
        ("a.pdf", build_pdf([["Page 1"], ["Page 2"]]), "no_text"),
        ("a.pdf", pdf_of(b"<< /Type /Pages /Kids [] /Count 0 >>"), "unreadable_file"),
        ("a.pdf", GOOD_PDF[: len(GOOD_PDF) // 8], "unreadable_file"),
        ("a.pdf", b"%PDF-", "unreadable_file"),
        ("a.txt", b"Page 1 of 1", "no_text"),  # nothing is left after cleaning
        ("a.txt", b" \n\t\n", "empty_file"),
        ("a.txt", b"\xef\xbb\xbf", "empty_file"),
    ],
)
def test_files_that_cannot_be_used(name: str, data: bytes, code: str) -> None:
    assert code_of(name, data) == code


SLOW_PDF = one_page_pdf(b" " * 60_000_000)  # 59 KB; takes about 3 s to read


def test_a_slow_file_is_killed_in_time(monkeypatch: pytest.MonkeyPatch) -> None:
    started: list[subprocess.Popen[bytes]] = []
    real = subprocess.Popen

    def spy(*args: Any, **kwargs: Any) -> Any:
        started.append(real(*args, **kwargs))
        return started[-1]

    monkeypatch.setattr(subprocess, "Popen", spy)
    result = check_file("slow.pdf", SLOW_PDF, settings(upload_parse_timeout_s=1.5))
    assert result.code == "parse_timeout" and result.seconds < 1.5
    (process,) = started
    assert process.returncode == -9  # killed, and waited for: no process is left behind


def test_a_file_that_needs_too_much_memory_is_stopped(logged: io.StringIO) -> None:
    huge = one_page_pdf(b"BT /F1 11 Tf (" + b"a" * 70_000_000 + b") Tj ET")
    small = settings(upload_parse_memory_mb=300)
    result = check_file("huge.pdf", huge, small)
    assert result.code == "unreadable_file" and result.seconds < 20
    # The limit itself did it: a thread ends the process on macOS, Linux refuses the memory.
    assert json.loads(logged.getvalue())["detail"] in {"exit 3", "MemoryError"}
    assert check_file("a.pdf", GOOD_PDF, small).code == "accepted"


def test_any_parser_error_becomes_a_code(monkeypatch: pytest.MonkeyPatch) -> None:
    def answer_with(error: BaseException) -> dict[str, Any]:
        def fail(*args: object) -> None:
            raise error

        monkeypatch.setattr(parse_worker, "check", fail)
        monkeypatch.setattr(parse_worker, "limit_this_process", lambda *a: None)
        job = {"name": "a", "mode": "text_only", "limits": {"memory_mb": 512, "timeout_s": 20}}
        return parse_worker.answer(io.BytesIO(json.dumps(job).encode() + b"\nPRIVATE"))

    for error in (KeyError("PRIVATE"), RecursionError("PRIVATE"), MemoryError("PRIVATE")):
        assert answer_with(error) == {"code": "unreadable_file", "detail": type(error).__name__}


@pytest.mark.parametrize(
    "script",
    ["import sys; sys.exit(1)", "print('no json')", "print('[1]')", "import os; os._exit(3)"],
)
def test_a_worker_that_dies_is_an_unreadable_file(
    monkeypatch: pytest.MonkeyPatch, script: str
) -> None:
    real = subprocess.run
    monkeypatch.setattr(subprocess, "run",
                        lambda args, **kw: real([sys.executable, "-c", script], **kw))  # fmt: skip
    assert code_of("a.pdf", GOOD_PDF) == "unreadable_file"


def test_the_worker_gets_no_secret(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GEMINI_API_KEY", "planted-key-value")
    monkeypatch.setenv("DATABASE_URL", "postgresql://u:planted@h/db")
    real, seen = subprocess.run, dict[str, Any]()

    def run(args: Any, **kw: Any) -> Any:
        seen.update(kw)
        return real(args, **kw)

    monkeypatch.setattr(subprocess, "run", run)
    assert code_of("a.pdf", GOOD_PDF) == "accepted"
    assert set(seen["env"]) == {"PYTHONPATH", "PYTHONDONTWRITEBYTECODE"}
    assert seen["cwd"] == "/" and "planted" not in str(seen["env"])


# ---------------------------------------------------------------- type


@pytest.mark.parametrize(
    ("name", "data", "code"),
    [
        ("REPORT.PDF", GOOD_PDF, None),
        ("a.txt", b"Plain text.", None),
        ("report.exe.pdf", GOOD_PDF, None),  # the last extension counts, and the content agrees
        ("report.pdf.exe", GOOD_PDF, "unsupported_type"),
        ("report.pdf", b"MZ\x90\x00", "type_mismatch"),
        ("report", GOOD_PDF, "unsupported_type"),
        (".pdf", GOOD_PDF, "unsupported_type"),
        ("report.pdf.", GOOD_PDF, "unsupported_type"),
        ("report.pdf", b"\n%PDF-1.4", "type_mismatch"),
        ("report.txt", GOOD_PDF, "type_mismatch"),
        ("report.md", b"PK\x03\x04\xff\xfe\x00", "type_mismatch"),
        ("report.txt", b"text\x00text", "type_mismatch"),
        ("report.txt", "text".encode("utf-16"), "bad_encoding"),
        ("report.txt", b"Jos\xe9", "bad_encoding"),
    ],
)
def test_extension_and_content_must_agree(name: str, data: bytes, code: str | None) -> None:
    assert type_problem(name, data) == code


# ---------------------------------------------------------------- names


@pytest.mark.parametrize(
    ("name", "safe"),
    [
        ("ANC21LA073.pdf", "ANC21LA073.pdf"),
        ("My report (final) v1.2 \u00e9\u09a6.pdf", "My report (final) v1.2 \u00e9\u09a6.pdf"),
        ("../../etc/passwd.txt", "passwd.txt"),
        ("C:\\Users\\x\\..\\report.pdf", "report.pdf"),
        ("/etc/", "file"),
        ("..", "file"),
        ("", "file"),
        ("evil.exe\x00.pdf", "evil.exe.pdf"),
        ("report.pdf\x00.exe", "report.pdf.exe"),
        ("a\r\nb\u2028c.txt", "abc.txt"),
        ("cod\u202efdp.exe", "codfdp.exe"),
        ("a\ud800.txt", "a.txt"),
        ("x" * 5_000 + ".pdf", "x" * 96 + ".pdf"),
        ("a." + "x" * 5_000, "a." + "x" * 98),
    ],
)
def test_names_are_made_safe(name: str, safe: str) -> None:
    assert safe_name(name) == safe
    assert safe_name(safe) == safe


@pytest.fixture
def logged(monkeypatch: pytest.MonkeyPatch) -> Iterator[io.StringIO]:
    stream, logger = io.StringIO(), logging.getLogger("ntsb.guard")
    monkeypatch.setattr(logger, "handlers", [logging.StreamHandler(stream)])
    monkeypatch.setattr(logger, "level", logging.INFO)
    logger.manager._clear_cache()  # type: ignore[attr-defined]
    yield stream


def test_the_log_line_hides_personal_data_in_the_name(logged: io.StringIO) -> None:
    check_file("a.b@example.org 907-555-0142.exe", b"x", DEFAULTS)
    line = json.loads(logged.getvalue())
    assert line["name"] == "[REDACTED:email] [REDACTED:phone].exe"
    assert (line["event"], line["code"]) == ("file_checked", "unsupported_type")


def test_a_rejection_never_shows_the_content_or_a_parser_message(logged: io.StringIO) -> None:
    bad = GOOD_PDF.replace(b"/Kids", b"/PRIVATE").replace(b"Line", b"PRIVATE")
    for name, data in (("a.pdf", bad[:900]), ("a.txt", b"PRIVATE \xe9"), ("a.exe", b"PRIVATE")):
        result = check_file(name, data, DEFAULTS)
        assert result.code != "accepted" and result.prepared is None
        assert result.message == MESSAGES[result.code].format()
        assert "PRIVATE" not in repr(result) + logged.getvalue()
        assert "Traceback" not in repr(result) + logged.getvalue()


def test_every_message_can_be_written() -> None:
    small = {"upload_max_bytes": 1, "upload_max_pages": 1, "upload_max_chars": 1}
    assert check_file("a.txt", b"xx", settings(**small)).message == (
        "The file is too large (limit: 1e-06 MB)."
    )
    assert check_file("a.txt", b"x" * 60_001, DEFAULTS).message == (
        "The file has too much text (limit: 60,000 characters)."
    )


def test_the_ingest_command_gets_a_plain_error() -> None:
    with pytest.raises(ParseError, match=r"^The file is empty\. \[empty_file\]$"):
        guarded_prepare(Path("a.txt"), b"")
