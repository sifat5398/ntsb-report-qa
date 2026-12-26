"""Validation of the /v1/ask body, before any dependency is created (API cases, D-034).

FastAPI creates every dependency (database connection, embedder, models) before it
reports a bad body. So the route validates here, in its first dependency, which raises
before the others start. A question is accepted or rejected, never changed.
"""

from __future__ import annotations

import unicodedata
from collections.abc import Sequence
from typing import Any

from fastapi import Request
from fastapi.exceptions import RequestValidationError
from pydantic import BaseModel, ValidationError

_ALLOWED_CONTROLS = "\t\n\r"


def _invalid(where: str, message: str) -> RequestValidationError:
    return RequestValidationError([{"loc": ("body", where), "msg": message, "type": "guard"}])


async def json_body[M: BaseModel](request: Request, model: type[M]) -> M:
    media_type = request.headers.get("content-type", "").split(";")[0].strip().lower()
    if media_type != "application/json":
        raise _invalid("Content-Type", "must be application/json")
    try:
        return model.model_validate_json(await request.body())
    except ValidationError as exc:
        # No input values in the error: they would come back in the response or the log.
        errors: list[Any] = [dict(e) for e in exc.errors(include_input=False, include_url=False)]
        raise RequestValidationError(errors) from None


def check_question_text(question: str) -> None:
    """The length is checked by the request model."""
    if not question.strip():
        raise _invalid("question", "The question is empty")
    if any(unicodedata.category(c) == "Cc" and c not in _ALLOWED_CONTROLS for c in question):
        raise _invalid("question", "The question contains control characters")


def check_document_ids(ids: Sequence[object] | None, limit: int) -> None:
    if ids is not None and len(ids) > limit:
        raise _invalid("document_ids", f"At most {limit} documents per question")
