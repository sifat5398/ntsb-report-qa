"""One error shape for every error (D-029):

    {"request_id": "...", "error": {"code": "...", "message": "..."}}

- 413 request_too_large   the body is over the limit (D-034)
- 422 invalid_request     bad input (schema, empty or too long question)
- 429 rate_limited        a question limit is reached; always with Retry-After (D-034)
- 503 unavailable         a provider is down, a quota is used up or a cap is reached;
                          a Retry-After header when we know how long to wait
- 500 internal_error      anything else; a plain message, never a key or a stack trace
"""

from __future__ import annotations

import logging
import math
import uuid
from collections.abc import Awaitable, Callable

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel

from app.embedding.base import EmbeddingError
from app.generation.answer import QuestionError
from app.generation.model import ModelError, ModelUnavailable

log = logging.getLogger("ntsb.api")


class ErrorDetail(BaseModel):
    code: str
    message: str


class ErrorBody(BaseModel):
    request_id: str
    error: ErrorDetail


# For the OpenAPI schema, so the frontend's types know the real error shape (D-035).
RESPONSES: dict[int | str, dict[str, object]] = {
    status: {"model": ErrorBody} for status in (413, 422, 429, 500, 503)
}


def request_id(request: Request) -> str:
    return str(getattr(request.state, "request_id", "") or uuid.uuid4())


def error_response(
    request: Request, status: int, code: str, message: str, retry_after: float | None = None
) -> JSONResponse:
    headers = {"X-Request-ID": request_id(request)}
    if retry_after is not None:
        headers["Retry-After"] = str(max(1, math.ceil(retry_after)))
    return JSONResponse(
        status_code=status,
        content={"request_id": request_id(request), "error": {"code": code, "message": message}},
        headers=headers,
    )


def install(app: FastAPI) -> None:
    @app.middleware("http")
    async def add_request_id(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        request.state.request_id = str(uuid.uuid4())
        response = await call_next(request)
        response.headers["X-Request-ID"] = request.state.request_id
        return response

    @app.exception_handler(RequestValidationError)
    async def invalid(request: Request, exc: RequestValidationError) -> JSONResponse:
        problems = "; ".join(
            f"{'.'.join(str(p) for p in e['loc'] if p != 'body')}: {e['msg']}".removeprefix(": ")
            for e in exc.errors()
        )
        return error_response(request, 422, "invalid_request", problems or "Invalid request")

    @app.exception_handler(QuestionError)
    async def bad_question(request: Request, exc: QuestionError) -> JSONResponse:
        return error_response(request, 422, "invalid_request", str(exc))

    @app.exception_handler(ModelUnavailable)
    async def model_down(request: Request, exc: ModelUnavailable) -> JSONResponse:
        log.warning("answer model unavailable: %s", exc)
        return error_response(
            request,
            503,
            "unavailable",
            "The answer model is not available right now. Please try again later.",
            exc.retry_after,
        )

    @app.exception_handler(EmbeddingError)
    async def embedder_down(request: Request, exc: EmbeddingError) -> JSONResponse:
        log.warning("embedding provider unavailable: %s", exc)
        return error_response(
            request,
            503,
            "unavailable",
            "The search service is not available right now. Please try again later.",
            None,
        )

    @app.exception_handler(ModelError)
    async def model_bug(request: Request, exc: ModelError) -> JSONResponse:
        log.error("answer model error: %s", exc)
        return error_response(request, 500, "internal_error", "Something went wrong.")

    @app.exception_handler(Exception)
    async def anything(request: Request, exc: Exception) -> JSONResponse:
        log.exception("unexpected error")
        return error_response(request, 500, "internal_error", "Something went wrong.")
