"""answer(): question -> retrieval -> three refusal layers -> cited answer (D-008, D-029).

The API, ask.py and the Phase 6 evaluation all call this, so they share one code path.

Refusals (each with its own reason; a refusal is a normal result, not an error):
- no_chunks         retrieval returned nothing; the model is not called
- low_evidence      layer (a): top cosine below `min_similarity` (OFF by default
                    until Phase 6 calibrates it; top_similarity is always logged)
- invalid_output    layer (b): the reply is not the fixed JSON shape
- model_refused     layer (b): the model said answerable = false
- no_citation       layer (c): no claims, or a claim without a citation
- invalid_citation  layer (c): an unknown source label, or a quote that is not an
                    exact passage of the chunk it cites. The WHOLE answer is
                    refused (owner's decision); each failed quote is logged with
                    its best fuzzy-match ratio and any other source containing it.
Provider failures are NOT refusals: ModelUnavailable / ModelError propagate (503/500).

Rerank (D-032, on by default): the vector top 50 is reordered by the answer model into
the top k. A failed rerank call (any error, 429, 503, cap, budget, timeout, unreadable
output) falls back to the vector top k and the answer still comes: a rerank failure is
never a refusal and never an error. The evaluation passes
`rerank_stop_on_unavailable=True` so a missing cached rerank reply stops the run.
"""

from __future__ import annotations

import json
import logging
import time
from collections.abc import Sequence
from dataclasses import asdict, dataclass, field
from typing import Final, Literal
from uuid import UUID

from app.embedding.base import Embedder
from app.generation.citations import best_fuzzy_ratio, check_quote, quote_page
from app.generation.model import AnswerModel
from app.generation.output import ANSWER_SCHEMA, OutputError, parse_answer
from app.generation.prompt import build_prompt
from app.ingestion.store import Conn
from app.retrieval.models import ChunkConfig
from app.retrieval.rerank import POOL, RerankOutcome, rerank_retrieval
from app.retrieval.service import RetrievalResult, Strategy, retrieve

# Chosen on dev by the D-030 selection rule (D-031): vector / small / collapse on.
DEFAULT_STRATEGY: Final = "vector"
# D-032: (c2) rerank kept on dev (D-030b); the product reranks the vector top 50.
DEFAULT_RERANK: Final = True

log = logging.getLogger("ntsb.answer")

RefusalReason = Literal[
    "no_chunks",
    "low_evidence",
    "invalid_output",
    "model_refused",
    "no_citation",
    "invalid_citation",
]
REFUSAL_TEXT = "I don't know. The documents do not contain this information."
MAX_QUESTION_CHARS = 500


@dataclass(frozen=True, slots=True)
class Citation:
    n: int  # the [n] marker in the answer text
    source: str  # "S3", the label the model used
    chunk_id: UUID
    document_id: UUID
    accident_number: str | None
    title: str
    section: str | None
    page: int  # where the quote starts
    page_start: int
    page_end: int
    quote: str  # as the model wrote it (verified after whitespace normalization)
    # True when the model's exact quote was over MAX_QUOTE_CHARS and `quote` is a
    # verbatim prefix of it, cut at a sentence end or at the limit (D-029, smoke test).
    quote_truncated: bool = False


@dataclass(frozen=True, slots=True)
class AnswerClaim:
    text: str
    citations: tuple[int, ...]  # Citation.n values


@dataclass(frozen=True, slots=True)
class QuoteFailure:
    claim: int  # index in the model's claims
    source: str
    quote: str
    problem: str  # unknown_source | too_short | too_long | not_found
    fuzzy_ratio: float | None  # best match against the cited chunk (log only)
    found_in: tuple[str, ...]  # other sources that DO contain the quote exactly


@dataclass
class AnswerResult:
    question: str
    refused: bool
    answer: str
    refusal_reason: RefusalReason | None
    claims: list[AnswerClaim]
    citations: list[Citation]
    retrieval: RetrievalResult
    top_similarity: float | None
    model: str | None = None
    tokens_in: int | None = None
    tokens_out: int | None = None
    cached: bool = False
    finish_reason: str | None = None  # MAX_TOKENS explains a cut-off invalid_output
    output_error: str | None = None
    quote_failures: list[QuoteFailure] = field(default_factory=list)
    timings_ms: dict[str, float] = field(default_factory=dict)
    rerank: RerankOutcome | None = None  # None when rerank was off


class QuestionError(ValueError):
    """The question itself is not acceptable (HTTP 422). Other ValueErrors are bugs."""


def check_question(question: str) -> str:
    q = question.strip()
    if not q:
        raise QuestionError("The question is empty")
    if len(q) > MAX_QUESTION_CHARS:
        raise QuestionError(f"The question is longer than {MAX_QUESTION_CHARS} characters")
    return q


def top_similarity(retrieval: RetrievalResult) -> float | None:
    sims = [c.similarity for c in retrieval.chunks if c.similarity is not None]
    return max(sims) if sims else None


def _refuse(result: AnswerResult, reason: RefusalReason) -> AnswerResult:
    result.refused, result.refusal_reason, result.answer = True, reason, REFUSAL_TEXT
    result.claims, result.citations = [], []
    return result


def answer_from_retrieval(
    question: str,
    retrieval: RetrievalResult,
    model: AnswerModel,
    *,
    min_similarity: float | None = None,
) -> AnswerResult:
    """Layers (a)-(c) on a finished retrieval. No database access."""
    result = AnswerResult(
        question=question,
        refused=False,
        answer="",
        refusal_reason=None,
        claims=[],
        citations=[],
        retrieval=retrieval,
        top_similarity=top_similarity(retrieval),
    )
    if not retrieval.chunks:
        return _refuse(result, "no_chunks")
    best = result.top_similarity
    if min_similarity is not None and (best is None or best < min_similarity):
        return _refuse(result, "low_evidence")

    prompt = build_prompt(question, retrieval.chunks)
    start = time.perf_counter()
    reply = model.generate(prompt.system, prompt.user, ANSWER_SCHEMA)
    result.timings_ms["generate"] = round((time.perf_counter() - start) * 1000, 2)
    result.model, result.cached = reply.model, reply.cached
    result.tokens_in, result.tokens_out = reply.tokens_in, reply.tokens_out
    result.finish_reason = reply.finish_reason

    try:
        parsed = parse_answer(reply.text)
    except OutputError as exc:
        result.output_error = str(exc)
        return _refuse(result, "invalid_output")
    if not parsed.answerable:
        return _refuse(result, "model_refused")
    if not parsed.claims or any(not c.citations for c in parsed.claims):
        return _refuse(result, "no_citation")

    citations: dict[tuple[str, str], Citation] = {}
    claims: list[AnswerClaim] = []
    for i, claim in enumerate(parsed.claims):
        numbers: list[int] = []
        for ref in claim.citations:
            chunk = prompt.sources.get(ref.source)
            if chunk is None:
                result.quote_failures.append(
                    QuoteFailure(i, ref.source, ref.quote, "unknown_source", None, ())
                )
                continue
            check = check_quote(ref.quote, chunk.text)
            if not check.ok:
                elsewhere = tuple(
                    label
                    for label, other in prompt.sources.items()
                    if label != ref.source and check_quote(ref.quote, other.text).ok
                )
                result.quote_failures.append(
                    QuoteFailure(
                        i,
                        ref.source,
                        ref.quote,
                        str(check.problem),
                        best_fuzzy_ratio(ref.quote, chunk.text),
                        elsewhere,
                    )
                )
                continue
            key = (ref.source, check.quote)
            if key not in citations:
                citations[key] = Citation(
                    n=len(citations) + 1,
                    source=ref.source,
                    chunk_id=chunk.chunk_id,
                    document_id=chunk.document_id,
                    accident_number=chunk.accident_number,
                    title=chunk.title,
                    section=chunk.section,
                    page=quote_page(chunk.text, chunk.spans, check),
                    page_start=chunk.page_start,
                    page_end=chunk.page_end,
                    quote=check.quote if check.truncated else ref.quote,
                    quote_truncated=check.truncated,
                )
            if citations[key].n not in numbers:
                numbers.append(citations[key].n)
        claims.append(AnswerClaim(claim.text, tuple(numbers)))
    if result.quote_failures:
        return _refuse(result, "invalid_citation")

    result.claims, result.citations = claims, list(citations.values())
    result.answer = " ".join(f"{c.text} {''.join(f'[{n}]' for n in c.citations)}" for c in claims)
    return result


def answer(
    conn: Conn,
    embedder: Embedder,
    model: AnswerModel,
    question: str,
    *,
    strategy: Strategy = DEFAULT_STRATEGY,
    config: ChunkConfig = "small",
    k: int = 10,
    document_ids: Sequence[UUID] | None = None,
    collapse: bool = True,
    min_similarity: float | None = None,
    rerank: bool = DEFAULT_RERANK,
    rerank_model: AnswerModel | None = None,
    rerank_stop_on_unavailable: bool = False,
) -> AnswerResult:
    """`rerank_model` is required while `rerank` is on (the default, D-032): it is the
    answer model with the rerank settings (rerank-v1, 256 tokens, 10 s timeout)."""
    if rerank and rerank_model is None:
        raise ValueError("rerank is on by default (D-032): pass rerank_model, or rerank=False")
    q = check_question(question)
    start = time.perf_counter()
    retrieval = retrieve(
        conn,
        embedder,
        q,
        strategy,
        config=config,
        k=max(POOL, k) if rerank else k,
        document_ids=document_ids,
        collapse=collapse,
    )
    timings = {"retrieve": round((time.perf_counter() - start) * 1000, 2)}
    outcome: RerankOutcome | None = None
    if rerank_model is not None and rerank:
        t = time.perf_counter()
        retrieval, outcome = rerank_retrieval(
            rerank_model, q, retrieval, top=k, stop_on_unavailable=rerank_stop_on_unavailable
        )
        timings["rerank"] = round((time.perf_counter() - t) * 1000, 2)
        if outcome.fallback is not None:
            log.warning(json.dumps({"event": "rerank_fallback", "fallback": outcome.fallback,
                                    "error": outcome.error}))  # fmt: skip
    result = answer_from_retrieval(q, retrieval, model, min_similarity=min_similarity)
    result.rerank = outcome
    result.timings_ms = {
        **timings,
        **result.timings_ms,
        "total": round((time.perf_counter() - start) * 1000, 2),
    }
    log.info(json.dumps(log_record(result)))
    return result


def log_record(result: AnswerResult) -> dict[str, object]:
    """One structured line per answer (D-029): the refusal rate is countable from day one."""
    r = result.retrieval
    return {
        "event": "answer",
        "question": result.question,
        "refused": result.refused,
        "refusal_reason": result.refusal_reason,
        "top_similarity": result.top_similarity,
        "strategy": r.strategy,
        "config": r.config,
        "k": r.k,
        "collapse": r.collapse,
        "collapsed": len(r.collapsed),
        "rerank": rerank_log(result.rerank),
        "chunks": [str(c.chunk_id) for c in r.chunks],
        "model": result.model,
        "cached": result.cached,
        "tokens_in": result.tokens_in,
        "tokens_out": result.tokens_out,
        "finish_reason": result.finish_reason,
        "citations": len(result.citations),
        "quotes_truncated": sum(c.quote_truncated for c in result.citations),
        "output_error": result.output_error,
        "quote_failures": [asdict(f) for f in result.quote_failures],
        "timings_ms": result.timings_ms,
    }


def rerank_log(outcome: RerankOutcome | None) -> dict[str, object] | None:
    """None: rerank off. Otherwise whether the reranked order was used and why not."""
    if outcome is None:
        return None
    return {
        "applied": outcome.fallback is None and outcome.ranking is not None,
        "fallback": outcome.fallback,
        "cached": outcome.reply.cached if outcome.reply is not None else None,
        "latency_ms": outcome.latency_ms,
    }
