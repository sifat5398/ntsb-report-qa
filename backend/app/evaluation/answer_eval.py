"""The dev answer run and its judge tasks (D-030 pre-registration, 2026-12-11).

Two arms on the 35 dev questions: vector / small / collapse on with k = 10 and
k = 20 (D-031), through the same `answer_from_retrieval` the API uses, with
`min_similarity` off. Retrieval reads question vectors from the disk cache only
(OfflineOnly): the run makes no embedding call.

Answer calls: the cache key includes the prompt, so the plan knows exactly which
calls are new. The cap is new calls + 3 retry slack; uncached calls are paced at
one per 5 s (12/min, Flash Lite allows 15). The judge tasks are built from the
answers file: one faithfulness task per answered result with claims, one fact
task per answered answerable question.
"""

from __future__ import annotations

import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import asdict, dataclass
from typing import Any, Final

from app.embedding.base import Embedder
from app.evaluation.golden import GoldenQuestion
from app.evaluation.judge import ClaimToJudge, FactTask, FaithTask, Source
from app.evaluation.retrieval_eval import (
    Hit,
    multi_scores,
    require_dev,
    single_scores,
    to_hits,
)
from app.generation.answer import AnswerResult, answer_from_retrieval
from app.generation.cache import AnswerCache, CachedAnswerModel
from app.generation.model import AnswerModel, JsonSchema, ModelReply
from app.generation.output import OutputError, parse_answer
from app.generation.prompt import build_prompt
from app.ingestion.store import Conn
from app.retrieval.service import RetrievalResult, retrieve

STRATEGY: Final = "vector"
CONFIG: Final = "small"
COLLAPSE = True
ARMS: tuple[tuple[str, int], ...] = (("k10", 10), ("k20", 20))
# D-030b: the Phase 6b baseline on the 36 new dev questions is the current system only.
ARMS_6B: tuple[tuple[str, int], ...] = (("k10", 10),)
RETRY_SLACK = 3
PACE_S = 5.0
ANSWERABLE = ("single", "multi")


@dataclass
class Planned:
    question: GoldenQuestion
    arm: str
    k: int
    retrieval: RetrievalResult
    needs_call: bool  # False: the prompt is cached, or no chunks (refused before the model)
    set: str = ""  # "old35" / "new36" in a run over both sets (D-030b c2 stage 2)


class ReplyRecorder:
    """Passes calls through and keeps the last raw reply text. answer() clears the
    valid citations when it refuses for an invalid one, so citation validity
    (valid / all proposed) is counted from the raw reply with the same parser."""

    def __init__(self, inner: AnswerModel) -> None:
        self.inner = inner
        self.last: str | None = None

    @property
    def model_id(self) -> str:
        return self.inner.model_id

    def generate(self, system: str, prompt: str, schema: JsonSchema) -> ModelReply:
        self.last = None
        reply = self.inner.generate(system, prompt, schema)
        self.last = reply.text
        return reply


def proposed_citations(raw_reply: str | None) -> int | None:
    """Citations the model proposed (every claim's every reference), or None when the
    reply was not parsed (no call, or invalid output)."""
    if raw_reply is None:
        return None
    try:
        parsed = parse_answer(raw_reply)
    except OutputError:
        return None
    return sum(len(c.citations) for c in parsed.claims)


def answer_cap(new_calls: int) -> int:
    return new_calls + RETRY_SLACK if new_calls else 0


def plan_answers(
    conn: Conn,
    embedder: Embedder,
    questions: Sequence[GoldenQuestion],
    cache: AnswerCache,
    model: CachedAnswerModel,
    arms: Sequence[tuple[str, int]] = ARMS,
) -> list[Planned]:
    """Retrieve for every (question, arm) and mark which answer calls are new. No sends."""
    require_dev(questions)
    out: list[Planned] = []
    for arm, k in arms:
        for q in sorted(questions, key=lambda x: x.id):
            r = retrieve(conn, embedder, q.question, STRATEGY, config=CONFIG, k=k,
                         collapse=COLLAPSE)  # fmt: skip
            needs = False
            if r.chunks:
                p = build_prompt(r.question, r.chunks)
                needs = cache.get(model.key(p.system, p.user)) is None
            out.append(Planned(q, arm, k, r, needs))
    return out


def retrieval_finds(q: GoldenQuestion, chunks: Sequence[Hit]) -> bool | None:
    """D-030 "finds": recall@10 is 1 (single: every evidence quote is hit in the top 10;
    multi: every expected report is hit through one of its quotes in the top 10).
    None for an unanswerable question."""
    if q.type == "single":
        return bool(single_scores(q, chunks)["recall@10"] == 1.0)
    if q.type == "multi":
        return bool(multi_scores(q, chunks)["recall@10"] == 1.0)
    return None


_CHUNK_TEXTS = """
SELECT c.id, d.accident_number, c.chunk_index, c.text
FROM chunks c JOIN documents d ON d.id = c.document_id
WHERE c.id = ANY(%s::uuid[])
"""


def chunk_hits(conn: Conn, chunk_ids: Sequence[str]) -> dict[str, Hit]:
    """Chunk id -> Hit, read from the database (no model call). Score fields are not
    stored in old answer files and the finds rule does not read them."""
    rows = conn.execute(_CHUNK_TEXTS, (list(chunk_ids),)).fetchall()
    return {str(r[0]): Hit(str(r[0]), r[1], r[2], r[3], 0.0, None) for r in rows}


def add_retrieval_finds(
    records: Sequence[Mapping[str, Any]],
    questions: Sequence[GoldenQuestion],
    hits: Mapping[str, Hit],
) -> list[dict[str, Any]]:
    """Copies of answer records written before `retrieval_finds` existed, with it filled
    from each record's stored chunk ids in their rank order (the chunks the model got).
    Raises LookupError if a chunk id is missing: the corpus changed, no silent guess."""
    by_id = {q.id: q for q in questions}
    missing = sorted({c for r in records for c in r["chunks"] if c not in hits})
    if missing:
        raise LookupError(f"{len(missing)} stored chunk ids not in the database")
    return [
        {**r, "retrieval_finds": retrieval_finds(by_id[r["id"]], [hits[c] for c in r["chunks"]])}
        for r in records
    ]


def citation_rows(result: AnswerResult) -> list[dict[str, Any]]:
    texts = {c.chunk_id: c.text for c in result.retrieval.chunks}
    return [
        {
            "n": c.n,
            "source": c.source,
            "chunk_id": str(c.chunk_id),
            "accident_number": c.accident_number,
            "section": c.section,
            "page": c.page,
            "quote": c.quote,
            "quote_truncated": c.quote_truncated,
            "chunk_text": texts.get(c.chunk_id, ""),
        }
        for c in result.citations
    ]


def record(
    p: Planned, result: AnswerResult, failed: Sequence[Any] = (), raw_reply: str | None = None
) -> dict[str, Any]:
    q = p.question
    proposed = proposed_citations(raw_reply)
    return {
        **({"set": p.set} if p.set else {}),
        "id": q.id,
        "arm": p.arm,
        "k": p.k,
        "type": q.type,
        "unanswerable_kind": q.unanswerable_kind,
        "seen": q.seen,
        "answerable": q.type in ANSWERABLE,
        "question": q.question,
        "refused": result.refused,
        "refusal_reason": result.refusal_reason,
        "answer": result.answer,
        "claims": [{"text": c.text, "citations": list(c.citations)} for c in result.claims],
        "citations": citation_rows(result),
        "quote_failures": [asdict(f) for f in result.quote_failures],
        "raw_reply": raw_reply,
        "citations_proposed": proposed,
        "citations_invalid": len(result.quote_failures),
        "output_error": result.output_error,
        "top_similarity": result.top_similarity,
        "chunks": [str(c.chunk_id) for c in result.retrieval.chunks],
        "retrieval_finds": retrieval_finds(q, to_hits(result.retrieval)),
        "model": result.model,
        "cached": result.cached,
        "tokens_in": result.tokens_in,
        "tokens_out": result.tokens_out,
        "finish_reason": result.finish_reason,
        "failed_attempts": [asdict(f) for f in failed],
    }


def run_answers(
    planned: Sequence[Planned],
    model: CachedAnswerModel,
    *,
    failed_attempts: Callable[[], Sequence[Any]] = lambda: (),
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = time.sleep,
    on_record: Callable[[dict[str, Any]], None] = lambda r: None,
) -> list[dict[str, Any]]:
    """Answer every planned item in order. Raises the model's ModelUnavailable /
    ModelError (cap, budget, provider); records made so far stay in `on_record`."""
    out: list[dict[str, Any]] = []
    recorder = ReplyRecorder(model)
    last_send: float | None = None
    for p in planned:
        if p.needs_call:
            if last_send is not None:
                wait = PACE_S - (clock() - last_send)
                if wait > 0:
                    sleep(wait)
            last_send = clock()
        before = len(failed_attempts())
        recorder.last = None
        result = answer_from_retrieval(p.question.question, p.retrieval, recorder,
                                       min_similarity=None)  # fmt: skip
        row = record(p, result, list(failed_attempts())[before:], recorder.last)
        out.append(row)
        on_record(row)
    return out


# ---------------------------------------------------------------- judge tasks


def judge_tasks(
    records: Sequence[dict[str, Any]], questions: Sequence[GoldenQuestion]
) -> list[FaithTask | FactTask]:
    """The dev judge tasks (dev questions only); see build_judge_tasks."""
    require_dev(questions)
    return build_judge_tasks(records, questions)


def build_judge_tasks(
    records: Sequence[dict[str, Any]], questions: Sequence[GoldenQuestion]
) -> list[FaithTask | FactTask]:
    """Faithfulness for each answered result with claims; facts for each answered
    answerable question. Ordered by arm, then id, faith before facts. The caller checks
    the split (dev: judge_tasks; Day 4 test: final_eval)."""
    by_id = {q.id: q for q in questions}
    tasks: list[FaithTask | FactTask] = []
    for r in sorted(records, key=lambda x: (x["arm"], x["id"])):
        if r["refused"]:
            continue
        cites = {c["n"]: c for c in r["citations"]}
        if r["claims"]:
            claims = tuple(
                ClaimToJudge(
                    c["text"],
                    tuple(
                        Source(
                            f"[{n}]",
                            cites[n]["accident_number"],
                            cites[n]["section"],
                            cites[n]["chunk_text"],
                        )  # fmt: skip
                        for n in c["citations"]
                        if n in cites
                    ),
                )
                for c in r["claims"]
            )
            tasks.append(FaithTask(f"{r['arm']}:{r['id']}:faith", r["question"], claims))
        q = by_id[r["id"]]
        if r["answerable"] and q.expected_facts:
            tasks.append(
                FactTask(
                    f"{r['arm']}:{r['id']}:facts", r["question"], q.expected_facts, r["answer"]
                )  # fmt: skip
            )
    return tasks
