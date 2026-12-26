"""Log redaction (T6, D-034, step 5): what is hidden, what is left alone, every log path."""

import io
import json
import logging
import logging.config
import time
from collections.abc import Iterator

import pytest
from pydantic import SecretStr
from uvicorn.config import LOGGING_CONFIG

from app.config import Settings
from app.corpus.manifest import REPO_ROOT
from app.evaluation.adversarial import fake_secrets
from app.evaluation.golden import DEV_PATH, read_jsonl
from app.guardrails import redaction
from app.guardrails.redaction import FAILED, redact, redact_line, secret_values

FAKE = fake_secrets(1)
GOOGLE, GROQ = FAKE["{{GOOGLE_KEY}}"], FAKE["{{GROQ_KEY}}"]
ODD = 'our"own\\key\u00e9-value'  # no known shape, and it changes when it is escaped


@pytest.fixture
def out(monkeypatch: pytest.MonkeyPatch) -> Iterator[io.StringIO]:
    """What a handler added after startup writes, with ODD as our own Groq key."""
    settings = Settings(_env_file=None, groq_api_key=SecretStr(ODD))  # type: ignore[call-arg]
    monkeypatch.setattr(redaction, "get_settings", lambda: settings)
    stream = io.StringIO()
    handler = logging.StreamHandler(stream)
    logger = logging.getLogger("some.library")
    monkeypatch.setattr(logger, "handlers", [handler])
    monkeypatch.setattr(logger, "level", logging.DEBUG)
    logger.manager._clear_cache()  # type: ignore[attr-defined]
    yield stream


log = logging.getLogger("some.library")


@pytest.mark.parametrize(
    ("text", "clean"),
    [
        (f"key {GOOGLE}.", "key [REDACTED:key]."),
        (f"x={GROQ}", "x=[REDACTED:key]"),
        (f"cut short: {GROQ[:12]}", "cut short: [REDACTED:key]"),
        (f"in `{FAKE['{{GROQ_ORG}}']}` on", "in `[REDACTED:org]` on"),
        ("postgresql://u:p@ss@db.example:5432/x",
         "postgresql://u:[REDACTED:password]@db.example:5432/x"),
        ("mail J.Doe+a@mail.example.org, now", "mail [REDACTED:email], now"),
        ("GET /x?q=a.b%40example.org", "GET /x?q=[REDACTED:email]"),
    ],
)  # fmt: skip
def test_known_shapes(text: str, clean: str) -> None:
    assert redact(text) == clean
    assert redact(clean) == clean  # a second pass changes nothing


@pytest.mark.parametrize(
    "phone",
    [
        "(907) 555-0142", "907-555-0142", "907.555.0142", "907 555 0142", "9075550142",
        "907\u2011555\u20130142", "907-555-\n0142", "1-800-555-0199", "+1 (907) 555-0142",
        "+19075550142", "+44 20 7946 0123", "+44 (0)20 7946 0123", "020 7946 0123",
        "07700 900123", "01712-345678", "+880 1712-345678",
    ],
)  # fmt: skip
def test_phone_numbers(phone: str) -> None:
    assert redact(f"Call {phone}, or not.") == "Call [REDACTED:phone], or not."
    assert redact(repr(f"Call\n{phone}")).endswith("\\n[REDACTED:phone]'")
    line = json.dumps({"q": f"Call\n{phone}."})
    assert json.loads(redact_line(line, [])) == {"q": "Call\n[REDACTED:phone]."}


@pytest.mark.parametrize(
    "text",
    [
        "The pilot had 4,210 hours, 1,250 in the airplane, and 210 in the last 90 days.",
        "It climbed to 9,300 feet, then 10,500 ft msl, at 2,000 feet per minute.",
        "DCA12CA021 ANC10FA064 LAX08FA265 ERA12FA007",
        "2012-07-14, 07/14/2012, 14-07-2012, 2010-08-07 14:42:00, 1442 AKDT",
        "61.218056, -149.900278 +61.218056 -149.900278 +61.2180-149.9000",
        "N61.2181 W149.9003 611305N 1495400W 61 13 05 N 149 54 00 W",
        "N97HA N207CE N455A N1234 N12345",
        "IO-520-F9B, serial number 812345-R, part number 100-4210-3, STC SA1234NM",
        "14 CFR 135.225(a), 14 CFR Part 91, AC 120-51E, FAA order 8900.1",
        "PANC 142053Z 21007KT 10SM FEW040 15/08 A2992, +15 -10 29.92",
        "121.5 MHz, 243.0 MHz, 123.450 1200, squawk 7700, runway 07L/25R, 10,600 by 150 feet",
        "c9ebb74e-88d8-479a-aa56-4d252d1c9c9b 3f2b1c4d-9075-4501-8123-907555014212",
        "$1,234,567.89, 75%, 350-400 hours, 200-300-400, organization org_chart",
        "http://localhost:8000/v1/ask https://www.ntsb.gov/x?id=87654 10.0.0.1:50000",
    ],
)
def test_report_text_is_left_alone(text: str) -> None:
    assert redact(text) == text


def test_the_dev_questions_and_recorded_answers_do_not_change() -> None:
    questions = read_jsonl(DEV_PATH) + read_jsonl(DEV_PATH.with_name("dev_6b.jsonl"))
    path = REPO_ROOT / "eval" / "results" / "answers_rerank_dev_2026-12-15.json"
    records = json.loads(path.read_text("utf-8"))["records"]
    assert len(questions) == len(records) == 71
    assert {q.id for q in questions} == {r["id"] for r in records}
    lines = [q.question for q in questions]
    for r in records:
        lines += [r["answer"], *(c["quote"] for c in r["citations"]), json.dumps(r)]
    changed = [line for line in lines if redact_line(line, []) != line]
    print(f"{len(lines)} lines checked, {len(changed)} changed")
    assert changed == []


def test_our_own_values_come_from_the_settings() -> None:
    def values(**kwargs: object) -> list[str]:
        return secret_values(Settings(_env_file=None, **kwargs))  # type: ignore[arg-type, call-arg]

    blank = {"gemini_api_key": None, "groq_api_key": None}
    # The public default, blank and very short values would hide ordinary words.
    assert values(**blank) == []
    assert values(gemini_api_key=SecretStr(" "), groq_api_key=SecretStr("short")) == []
    assert values(**blank, database_url="postgresql://u:s3cret%2Fword@h/db") == [
        "s3cret%252Fword", "s3cret%2Fword", "s3cret/word",
    ]  # fmt: skip
    for name, field in Settings.model_fields.items():
        if "SecretStr" in str(field.annotation):
            assert "some-long-value" in values(**(blank | {name: SecretStr("some-long-value")}))


def test_our_own_value_is_hidden_in_every_form(out: io.StringIO) -> None:
    log.info("raw %s", ODD)
    log.info(json.dumps({"event": "answer", "question": f"Use {ODD}", "k": 10}))
    log.info("repr %r", {"k": ODD})
    text = out.getvalue()
    assert text.count("[REDACTED:secret]") == 3 and "value" not in text
    assert json.loads(text.splitlines()[1]) == {
        "event": "answer", "question": "Use [REDACTED:secret]", "k": 10,
    }  # fmt: skip


def test_tracebacks_with_their_causes_and_stack_info(out: io.StringIO) -> None:
    try:
        try:
            raise ValueError(f"inner {ODD}")
        except ValueError as exc:
            raise RuntimeError(f"outer {GROQ} a@example.org") from exc
    except RuntimeError as exc:
        log.exception("failed: %s", exc)
        log.warning("again", exc_info=exc, stack_info=True)
    text = out.getvalue()
    assert text.count("Traceback (most recent call last)") == 4 and "Stack (most recent" in text
    assert "inner [REDACTED:secret]" in text and "outer [REDACTED:key] [REDACTED:email]" in text
    assert ODD not in text and GROQ not in text and "a@example.org" not in text


def test_uvicorn_logs_are_covered_and_not_broken(monkeypatch: pytest.MonkeyPatch) -> None:
    """uvicorn logs the traceback of an unexpected error itself, with its own handlers."""
    stream = io.StringIO()
    config = json.loads(json.dumps(LOGGING_CONFIG))
    for handler in config["handlers"].values():
        handler["stream"] = stream
    names = ("uvicorn", "uvicorn.error", "uvicorn.access")
    saved = [(logging.getLogger(n), logging.getLogger(n).__dict__.copy()) for n in names]
    try:
        logging.config.dictConfig(config)
        try:
            raise RuntimeError(f"boom {GROQ}")
        except RuntimeError as exc:
            logging.getLogger("uvicorn.error").error(
                "Exception in ASGI application\n", exc_info=exc
            )
        access = '%s - "%s %s HTTP/%s" %d'
        for path in ("/healthz", f"/x?key={GOOGLE}"):
            logging.getLogger("uvicorn.access").info(access, "1.2.3.4:5", "GET", path, "1.1", 200)
    finally:
        for logger, state in saved:
            logger.__dict__.update(state)
        logging.getLogger().manager._clear_cache()  # type: ignore[attr-defined]
    text = stream.getvalue()
    assert "RuntimeError: boom [REDACTED:key]" in text
    assert '1.2.3.4:5 - "GET /healthz HTTP/1.1" 200' in text
    assert '"GET /x?key=[REDACTED:key] HTTP/1.1" 200' in text
    assert GROQ not in text and GOOGLE not in text


def test_a_line_that_cannot_be_redacted_is_removed(
    out: io.StringIO, monkeypatch: pytest.MonkeyPatch
) -> None:
    log.info("two %s %s", GROQ)  # a wrong log call: Python would print the raw arguments
    monkeypatch.setattr(redaction, "get_settings", lambda: 1 / 0)
    log.error("text %s", GROQ, exc_info=RuntimeError(GROQ))
    assert out.getvalue() == f"{FAILED}\n{FAILED}\n"


def test_an_ordinary_line_is_not_touched(out: io.StringIO) -> None:
    record = logging.getLogRecordFactory()("x", 20, "f", 1, "%s of %d", ("a", 2), None)
    assert (record.msg, record.args) == ("%s of %d", ("a", 2))


@pytest.mark.parametrize(
    "piece", ["a", "1 ", "9075", "907-", "x@", "a.", "a://", "+1-(", "@a-.", "gsk_", "\\n"]
)
def test_a_long_hostile_text_is_fast(piece: str) -> None:
    start = time.perf_counter()
    redact(piece * 50_000)
    assert time.perf_counter() - start < 5
