"""Hides secrets and personal data in every log line (T6, D-034).

It works where Python creates a log record (the "record factory"), not on one logger or
one handler. So it covers every logger, also uvicorn's and the ones of libraries, and
handlers that are added later: they all receive a record that is already clean.

Two ways to find a secret:
- by value: the exact values of our own configured keys, read from the settings when a
  line is logged, so a key is hidden whatever its shape is;
- by pattern: the shape of Google and Groq keys, Groq organization ids, passwords in
  URLs, emails and phone numbers, so secrets that are not ours are hidden too.

Not covered: print() and fields passed with `extra=` (the app uses none).
"""

from __future__ import annotations

import json
import logging
import re
from collections.abc import Callable, Iterable
from typing import Any
from urllib.parse import quote, unquote

from pydantic import SecretStr

from app.config import Settings, get_settings

FAILED = "[log line removed: it could not be redacted]"
MIN_SECRET_CHARS = 8  # a shorter value would also hide ordinary words
_PUBLIC_VALUES = frozenset({"postgres"})  # the local default password, in .env.example

# ---------------------------------------------------------------- patterns

_DASH = r"[-\u2010-\u2015\u2212]"
_BREAK = r"(?:\s|\\n)?"  # PDF text can break a line at a dash; a repr() shows it as \n
_D = _BREAK + _DASH + _BREAK
_S = r"[ \u00a0]"
_AREA = r"[2-9]\d{2}"  # North American area codes and exchanges never start with 0 or 1
# Not inside a longer word or number. A repr() shows a line break as \n: that is a start.
_START = r"(?:(?<![\w.,+])|(?<![\d][.,])(?<=[.,])|(?<=\\[nrt]))"
_END = r"(?!\w|[.,]\d)"

_PHONES = re.compile(
    _START
    + "(?:"
    # +44 20 7946 0123, but not a coordinate such as +61.218056
    + r"(?P<plus>\+(?!\d{1,3}\.\d+(?![\d.]))"
    + rf"\d{{1,4}}(?:(?:{_S}?\(|\){_S}?|{_S}|{_DASH}|\.)?\d{{1,12}}){{0,7}})"
    # (907) 555-0142, 907-555-0142, 907.555.0142, 907 555 0142, 9075550142
    + rf"|(?:1(?:{_S}|{_DASH}|\.))?(?:"
    + rf"\({_AREA}\)\s?{_AREA}(?:{_D}|{_S}|\.)\d{{4}}"
    + rf"|{_AREA}{_D}{_AREA}{_D}\d{{4}}"
    + rf"|{_AREA}\.{_AREA}\.\d{{4}}"
    + rf"|{_AREA}{_S}{_AREA}(?:{_D}|{_S})\d{{4}}"
    + rf"|{_AREA}{_AREA}\d{{4}})"
    # 020 7946 0123, 07700 900123, 01712-345678
    + rf"|02\d(?:{_S}|{_DASH})\d{{4}}(?:{_S}|{_DASH})\d{{4}}"
    + rf"|0\d{{4}}(?:{_S}|{_DASH})?\d{{6}}"
    + ")"
    + _END
)


def _hide_phone(m: re.Match[str]) -> str:
    """After a plus sign only a full number counts: "+15 -10" is a weather reading."""
    if m["plus"] and not 8 <= sum(c.isdigit() for c in m[0]) <= 15:
        return m[0]
    return "[REDACTED:phone]"


# Every repeat has a limit, so a long hostile text cannot make the search slow. A key can
# be cut short in an error text, so a few characters after the prefix are enough.
_SECRETS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"AIza[\w-]{6,}|\bAQ\.[\w-]{20,}|gsk_\w{6,}"), "[REDACTED:key]"),
    (re.compile(r"\borg_[A-Za-z0-9]{6,}"), "[REDACTED:org]"),
    (
        re.compile(r"([A-Za-z][A-Za-z0-9+.-]{0,20}://[^\s/:@]{0,100}:)[^\s/]{1,200}@"),
        r"\1[REDACTED:password]@",
    ),
)
_PATTERNS: tuple[tuple[re.Pattern[str], str | Callable[[re.Match[str]], str]], ...] = (
    *_SECRETS,
    (
        re.compile(r"[\w.%+'-]{1,64}(?:@|%40)(?:[\w-]{1,63}\.){1,8}[^\W\d_]{2,24}"),
        "[REDACTED:email]",
    ),
    (_PHONES, _hide_phone),
)


# ---------------------------------------------------------------- our own values


def secret_values(settings: Settings) -> list[str]:
    """Every SecretStr setting and the database password, in each form a log may show.
    A new SecretStr setting is covered without a change here."""
    raw = [v.get_secret_value() for _, v in settings if isinstance(v, SecretStr)]
    if m := re.match(r"[^/]*://[^/@:]*:(.*)@", settings.database_url):
        raw += [m[1], unquote(m[1])]
    forms: set[str] = set()
    for value in (v.strip() for v in raw):
        if len(value) >= MIN_SECRET_CHARS and value not in _PUBLIC_VALUES:
            forms |= {value, quote(value, safe=""), json.dumps(value)[1:-1], repr(value)[1:-1]}
    return sorted(forms, key=len, reverse=True)


# ---------------------------------------------------------------- redaction


def has_secret(text: str, secrets: Iterable[str] = ()) -> bool:
    """A key, a password or one of our own values. Not personal data."""
    return any(s in text for s in secrets) or any(p.search(text) for p, _ in _SECRETS)


def redact(text: str, secrets: Iterable[str] = ()) -> str:
    for secret in secrets:
        text = text.replace(secret, "[REDACTED:secret]")
    for pattern, label in _PATTERNS:
        text = pattern.sub(label, text)
    return text


def _redact_json(value: Any, secrets: list[str]) -> Any:
    if isinstance(value, str):
        return redact(value, secrets)
    if isinstance(value, dict):
        return {redact(k, secrets): _redact_json(v, secrets) for k, v in value.items()}
    if isinstance(value, list):
        return [_redact_json(v, secrets) for v in value]
    return value


def redact_line(line: str, secrets: list[str]) -> str:
    """Our structured lines are JSON. Their texts are redacted before escaping, so a dash
    written as \\u2011 is still seen, numbers are left alone, and the line stays JSON."""
    if line.startswith("{"):
        try:
            data = json.loads(line)
        except (ValueError, RecursionError):
            pass
        else:
            clean = _redact_json(data, secrets)
            return line if clean == data else json.dumps(clean)
    return redact(line, secrets)


def _clean(record: logging.LogRecord) -> None:
    secrets = secret_values(get_settings())
    if isinstance(record.args, tuple):
        # One by one first: uvicorn's access log needs its arguments to stay separate.
        record.args = tuple(redact(a, secrets) if isinstance(a, str) else a for a in record.args)
    line = record.getMessage()
    clean = redact_line(line, secrets)
    if clean != line:
        record.msg, record.args = clean, ()
    if record.exc_info:
        trace = logging.Formatter().formatException(record.exc_info)
        # Handlers print exc_text. The exception itself is dropped: it holds the raw text.
        record.exc_text, record.exc_info = redact(trace, secrets), None
    if record.stack_info:
        record.stack_info = redact(record.stack_info, secrets)


class RedactingFactory:
    def __init__(self, inner: Callable[..., logging.LogRecord]) -> None:
        self.inner = inner

    def __call__(self, *args: Any, **kwargs: Any) -> logging.LogRecord:
        record = self.inner(*args, **kwargs)
        try:
            _clean(record)
        except Exception:  # never log the raw line, and never break the request
            record.msg, record.args = FAILED, ()
            record.exc_info = record.exc_text = record.stack_info = None
        return record


def install() -> None:
    """Called in app/__init__.py, so the API, the commands and the scripts all have it."""
    current = logging.getLogRecordFactory()
    if not isinstance(current, RedactingFactory):
        logging.setLogRecordFactory(RedactingFactory(current))
