"""The first two checks on a question: body size (413), then rate limit (429) (D-034).

Plain ASGI, so both run before FastAPI parses the body or creates a dependency. The body
is read here only up to the limit, whatever Content-Length says, and then replayed.
"""

from __future__ import annotations

import json
import logging
import time
from collections.abc import Callable

from fastapi import FastAPI
from starlette.requests import Request
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.api.errors import error_response
from app.config import Settings, get_settings
from app.guardrails.client_ip import client_address
from app.guardrails.limits import QuestionLimiter, QuestionLimits

log = logging.getLogger("ntsb.guard")

GUARDED = ("POST", "/v1/ask")
_MESSAGES = {
    "per_minute": "Too many questions in one minute. Please wait and try again.",
    "per_day": "You have reached today's question limit. It resets at midnight UTC.",
    "per_day_total": "The app has reached today's question limit. It resets at midnight UTC.",
}


def new_limiter(settings: Settings, clock: Callable[[], float] = time.time) -> QuestionLimiter:
    limits = QuestionLimits(
        per_minute_per_ip=settings.ask_per_minute_per_ip,
        per_day_per_ip=settings.ask_per_day_per_ip,
        per_day_total=settings.ask_per_day_total,
        max_addresses=settings.rate_limit_max_addresses,
    )
    return QuestionLimiter(limits, clock)


def install(app: FastAPI) -> None:
    """Call before errors.install(), so that the request id is set outside this layer."""
    app.state.question_limiter = None  # made at the first question; tests set their own
    app.add_middleware(QuestionGuard)


async def _read_body(receive: Receive, limit: int) -> bytes | None:
    """The whole body, or None when it is over the limit or the client is gone."""
    body = bytearray()
    while True:
        message = await receive()
        if message["type"] != "http.request":
            return None
        body += message.get("body", b"")
        if len(body) > limit:
            return None
        if not message.get("more_body", False):
            return bytes(body)


def _replay(body: bytes, receive: Receive) -> Receive:
    sent = False

    async def replayed() -> Message:
        nonlocal sent
        if sent:
            return await receive()
        sent = True
        return {"type": "http.request", "body": body, "more_body": False}

    return replayed


class QuestionGuard:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or (scope["method"], scope["path"]) != GUARDED:
            await self.app(scope, receive, send)
            return
        request, settings = Request(scope), get_settings()

        declared = request.headers.get("content-length", "")
        too_large = declared.isdecimal() and int(declared) > settings.ask_max_body_bytes
        body = None if too_large else await _read_body(receive, settings.ask_max_body_bytes)
        if body is None:
            response = error_response(
                request, 413, "request_too_large",
                f"The request is too large (limit: {settings.ask_max_body_bytes} bytes).",
            )  # fmt: skip
            await response(scope, receive, send)
            return

        state = scope["app"].state
        if state.question_limiter is None:
            state.question_limiter = new_limiter(settings)
        address = client_address(
            request.client.host if request.client else None,
            request.headers.getlist("x-forwarded-for"),
            trusted_proxy=settings.trusted_proxy,
        )
        blocked = state.question_limiter.check(address)
        if blocked is not None:
            log.info(json.dumps({"event": "rate_limited", "reason": blocked.reason}))
            response = error_response(request, 429, "rate_limited", _MESSAGES[blocked.reason],
                                      blocked.retry_after_s)  # fmt: skip
            await response(scope, receive, send)
            return
        await self.app(scope, _replay(body, receive), send)
