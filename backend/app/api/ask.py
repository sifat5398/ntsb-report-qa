"""POST /v1/ask (DESIGN.md §6, D-029). A refusal is HTTP 200 with refused = true."""

from __future__ import annotations

from collections.abc import Iterator
from typing import Annotated, Literal
from uuid import UUID

import psycopg
from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, ConfigDict, Field

from app.api.errors import request_id
from app.config import get_settings
from app.embedding.base import Embedder
from app.embedding.budget import DailyBudget
from app.embedding.cache import CachedEmbedder, EmbeddingCache
from app.embedding.gemini import GeminiEmbedder
from app.generation.answer import (
    DEFAULT_RERANK,
    DEFAULT_STRATEGY,
    MAX_QUESTION_CHARS,
    AnswerResult,
    answer,
    rerank_log,
)
from app.generation.cache import DEFAULT_RERANK_CACHE, AnswerCache
from app.generation.factory import gemini_answer_model, gemini_rerank_model
from app.generation.model import AnswerModel, ModelError
from app.guardrails.request_checks import check_document_ids, check_question_text, json_body
from app.ingestion.store import Conn

router = APIRouter(prefix="/v1")


class AskRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    question: str = Field(min_length=1, max_length=MAX_QUESTION_CHARS)
    strategy: Literal["vector", "hybrid"] = DEFAULT_STRATEGY  # "keyword" is a diagnostic only
    config: Literal["small", "large"] = "small"
    k: int = Field(default=10, ge=1, le=20)
    document_ids: list[UUID] | None = None
    collapse: bool = True
    # D-032: the vector top 50 is reranked into the top k; a failed rerank falls back
    # to the vector top k. Only k = 10 with vector search was measured (dev).
    rerank: bool = DEFAULT_RERANK


class CitationOut(BaseModel):
    n: int
    chunk_id: UUID
    document_id: UUID
    accident_number: str | None
    title: str
    section: str | None
    page: int
    page_start: int
    page_end: int
    quote: str
    quote_truncated: bool  # an exact quote over 400 characters, cut to a verbatim prefix


class ClaimOut(BaseModel):
    text: str
    citations: list[int]


class RerankOut(BaseModel):
    applied: bool  # False: the vector order was used (see fallback)
    fallback: str | None  # "unavailable", "model_error" or "bad_output"
    cached: bool | None
    latency_ms: float | None


class RetrievalOut(BaseModel):
    strategy: str
    config: str
    k: int
    collapse: bool
    top_similarity: float | None
    chunk_ids: list[UUID]
    rerank: RerankOut | None  # None when the request turned rerank off


class UsageOut(BaseModel):
    model: str | None
    cached: bool
    tokens_in: int | None
    tokens_out: int | None
    latency_ms: dict[str, float]


class AskResponse(BaseModel):
    request_id: str
    refused: bool
    answer: str
    refusal_reason: str | None
    claims: list[ClaimOut]
    citations: list[CitationOut]
    retrieval: RetrievalOut
    usage: UsageOut


def get_conn() -> Iterator[Conn]:
    # Retrieval needs autocommit (its SET LOCAL settings live in its own transaction).
    with psycopg.connect(get_settings().database_url, autocommit=True) as conn:
        yield conn


def get_embedder() -> Iterator[Embedder]:
    settings = get_settings()
    key = settings.gemini_api_key
    if key is None or not key.get_secret_value().strip():
        raise ModelError("GEMINI_API_KEY is not set")
    cache = EmbeddingCache()
    budget = DailyBudget(settings.embedding_ledger_path)
    try:
        raw = GeminiEmbedder(key, budget=budget, max_requests_per_run=3)  # 1 question, retries
        yield Embedder(CachedEmbedder(raw, cache))
    finally:
        cache.close()
        budget.close()


def get_answer_model() -> Iterator[AnswerModel]:
    cache = AnswerCache()
    model, raw = gemini_answer_model(get_settings(), cache, max_requests=3)
    try:
        yield model
    finally:
        cache.close()
        raw.budget.close()


def get_rerank_model() -> Iterator[AnswerModel]:
    cache = AnswerCache(DEFAULT_RERANK_CACHE)
    model, raw = gemini_rerank_model(get_settings(), cache, max_requests=1)
    try:
        yield model
    finally:
        cache.close()
        raw.budget.close()


def to_response(rid: str, result: AnswerResult) -> AskResponse:
    r = result.retrieval
    return AskResponse(
        request_id=rid,
        refused=result.refused,
        answer=result.answer,
        refusal_reason=result.refusal_reason,
        claims=[ClaimOut(text=c.text, citations=list(c.citations)) for c in result.claims],
        citations=[
            CitationOut(
                n=c.n,
                chunk_id=c.chunk_id,
                document_id=c.document_id,
                accident_number=c.accident_number,
                title=c.title,
                section=c.section,
                page=c.page,
                page_start=c.page_start,
                page_end=c.page_end,
                quote=c.quote,
                quote_truncated=c.quote_truncated,
            )
            for c in result.citations
        ],
        retrieval=RetrievalOut(
            strategy=r.strategy,
            config=r.config,
            k=r.k,
            collapse=r.collapse,
            top_similarity=result.top_similarity,
            chunk_ids=[c.chunk_id for c in r.chunks],
            rerank=rerank_out(result),
        ),
        usage=UsageOut(
            model=result.model,
            cached=result.cached,
            tokens_in=result.tokens_in,
            tokens_out=result.tokens_out,
            latency_ms=result.timings_ms,
        ),
    )


def rerank_out(result: AnswerResult) -> RerankOut | None:
    log = rerank_log(result.rerank)
    return None if log is None else RerankOut.model_validate(log)


async def valid_body(request: Request) -> AskRequest:
    """Must stay the FIRST dependency of ask(): it raises before the others are created."""
    body = await json_body(request, AskRequest)
    check_question_text(body.question)
    check_document_ids(body.document_ids, get_settings().ask_max_document_ids)
    return body


# valid_body reads the body itself, so the API docs need its schema from here.
_BODY_DOCS = {
    "requestBody": {
        "required": True,
        "content": {"application/json": {"schema": AskRequest.model_json_schema()}},
    }
}


@router.post("/ask", response_model=AskResponse, openapi_extra=_BODY_DOCS)
def ask(
    body: Annotated[AskRequest, Depends(valid_body)],
    request: Request,
    conn: Annotated[Conn, Depends(get_conn)],
    embedder: Annotated[Embedder, Depends(get_embedder)],
    model: Annotated[AnswerModel, Depends(get_answer_model)],
    rerank_model: Annotated[AnswerModel, Depends(get_rerank_model)],
) -> AskResponse:
    result = answer(
        conn,
        embedder,
        model,
        body.question,
        strategy=body.strategy,
        config=body.config,
        k=body.k,
        document_ids=body.document_ids,
        collapse=body.collapse,
        min_similarity=get_settings().refusal_min_similarity,
        rerank=body.rerank,
        rerank_model=rerank_model,
    )
    return to_response(request_id(request), result)
