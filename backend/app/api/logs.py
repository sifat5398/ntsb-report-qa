"""What the running API writes to its log (D-036, step 2).

One JSON line per question: when, how it ended, how long each part took, whether the rerank
fell back, and which Gemini calls failed. **Never the question, the answer or an address.**

Two older log lines hold the question (`ntsb.answer` in the frozen core, `question_blocked`
in ask.py). Both are INFO lines, so the running server writes INFO only for QUESTIONS.
Warnings pass, but the formatter removes the question from them, and of an exception it
keeps only the type and the code lines: a message can quote what it failed on.

`configure()` runs when the server starts, not at import, so tests and scripts keep their
own logging. Every line has already passed the redaction of app/guardrails/redaction.py.
"""

from __future__ import annotations

import json
import logging
import re
import sys
import time
from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from fastapi import FastAPI, Request
from starlette.types import ASGIApp, Message, Receive, Scope, Send

QUESTIONS = "questions"  # not below "ntsb", whose INFO lines are off
log = logging.getLogger(QUESTIONS)
ASK = ("POST", "/v1/ask")
HIDDEN = "[question]"


@dataclass(slots=True)
class _Seen:
    """One question on its way through the app. Only in memory."""

    request_body: bytearray = field(default_factory=bytearray)
    reply: bytearray = field(default_factory=bytearray)
    status: int = 500  # stays when the app raises before it answers
    request_id: str | None = None
    clients: list[Any] = field(default_factory=list)  # the Gemini clients it used


_current: ContextVar[_Seen | None] = ContextVar("current_question", default=None)


def track(request: Request, client: object) -> None:
    """ask.py: count the failed calls of this Gemini client in the line of this question."""
    clients = getattr(request.state, "gemini_clients", None)
    if clients is not None:
        clients.append(client)


def _parsed(body: bytes | bytearray) -> dict[str, Any]:
    try:
        data = json.loads(bytes(body))
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


def failed_calls(clients: Sequence[Any]) -> list[int | None]:
    """The HTTP status of every failed Gemini call; None for a timeout or a lost connection."""
    out: list[int | None] = []
    for client in clients:
        out += [attempt.status for attempt in getattr(client, "failed_attempts", [])]
        for cause in getattr(client, "failures", []):  # the embedder keeps texts only
            found = re.match(r"HTTP (\d{3})\b", cause)
            out.append(int(found[1]) if found else None)
    return out


def question_record(seen: _Seen, started: datetime, seconds: float) -> dict[str, object]:
    """Only the fields named here can reach the log, whatever the reply holds."""
    reply = _parsed(seen.reply)
    ok = seen.status == 200
    rerank = (reply.get("retrieval") or {}).get("rerank") or {}
    usage = reply.get("usage") or {}
    failed = failed_calls(seen.clients)
    if ok:
        outcome = "refused" if reply.get("refused") else "answered"
    else:
        outcome = str((reply.get("error") or {}).get("code") or "internal_error")
    return {
        "event": "question",
        "time": started.isoformat(timespec="milliseconds"),
        "request_id": seen.request_id,
        "status": seen.status,
        "outcome": outcome,
        "refusal_reason": reply.get("refusal_reason") if ok else None,
        "ms": round(seconds * 1000),
        "ms_parts": usage.get("latency_ms") or {},
        "rerank_fallback": rerank.get("fallback"),  # null: the rerank worked, or never ran
        "cached": bool(usage.get("cached")),
        "gemini_failed": failed,
        "gemini_503": failed.count(503),
    }


class QuestionLog:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or (scope["method"], scope["path"]) != ASK:
            await self.app(scope, receive, send)
            return
        seen = _Seen()
        scope.setdefault("state", {})["gemini_clients"] = seen.clients
        _current.set(seen)  # not reset: uvicorn logs an unexpected error after we are done
        started, clock = datetime.now(UTC), time.perf_counter()

        async def reading() -> Message:
            message = await receive()
            if len(seen.request_body) < 65_536:  # the app itself stops reading earlier
                seen.request_body += message.get("body", b"")
            return message

        async def sending(message: Message) -> None:
            if message["type"] == "http.response.start":
                seen.status = message["status"]
                headers = dict(message.get("headers", []))
                seen.request_id = headers.get(b"x-request-id", b"").decode() or None
            elif message["type"] == "http.response.body":
                seen.reply += message.get("body", b"")
            await send(message)

        try:
            await self.app(scope, reading, sending)
        finally:
            seconds = time.perf_counter() - clock
            # The reply to an unexpected error is written outside this layer.
            seen.request_id = seen.request_id or scope["state"].get("request_id")
            log.info(json.dumps(question_record(seen, started, seconds)))


# ---------------------------------------------------------------- the server's log


def without_question(text: str) -> str:
    seen = _current.get()
    question = _parsed(seen.request_body).get("question") if seen is not None else None
    if not isinstance(question, str) or not question.strip():
        return text
    forms = {question, question.strip(), " ".join(question.split())}
    forms |= {json.dumps(form)[1:-1] for form in forms} | {repr(form)[1:-1] for form in forms}
    for form in sorted(forms, key=len, reverse=True):
        text = text.replace(form, HIDDEN)
    return text


def code_lines(trace: str) -> list[str]:
    """Of a printed traceback only `File ..., line ...` and the type of each exception."""
    out, inside = [], False
    for line in trace.splitlines():
        if line.startswith("Traceback (most recent call last)"):
            inside = True
        elif inside and re.match(r'  File "[^"]*", line \d+, in ', line):
            out.append(line.strip())
        elif inside and line[:1].strip():  # the first line that is not indented
            out.append(line.split(":")[0])
            inside = False
    return out


class JsonLines(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        if record.name == QUESTIONS:
            return record.getMessage()  # already JSON, made of named fields only
        line: dict[str, object] = {
            "event": "log",
            "time": datetime.fromtimestamp(record.created, UTC).isoformat(timespec="milliseconds"),
            "level": record.levelname,
            "logger": record.name,
            "message": without_question(record.getMessage()),
        }
        trace = record.exc_text or (
            self.formatException(record.exc_info) if record.exc_info else ""
        )
        if trace:
            line["trace"] = code_lines(trace)
        return json.dumps(line, ensure_ascii=False)


def configure() -> None:
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(JsonLines())
    root = logging.getLogger()
    root.handlers = [handler]
    root.setLevel(logging.WARNING)
    logging.getLogger("ntsb").setLevel(logging.WARNING)  # the two INFO lines with a question
    log.setLevel(logging.INFO)
    for name in ("uvicorn", "uvicorn.error"):  # the same format for the server's own lines
        logger = logging.getLogger(name)
        logger.handlers, logger.propagate = [], True
    access = logging.getLogger("uvicorn.access")  # it holds addresses
    access.handlers, access.propagate, access.disabled = [], False, True


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    configure()
    yield


def install(app: FastAPI) -> None:
    app.add_middleware(QuestionLog)
