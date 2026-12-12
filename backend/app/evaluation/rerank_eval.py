"""(c2) Rerank, stage 1: retrieval only (D-030b pre-registration, 2026-12-12).

For every dev question (old 35 and new 36, unanswerable ones too): the vector top 10
(the current system) and the vector top 50 pool (small, collapse on), then the
answer model reorders the pool into a top 10 (app.retrieval.rerank). Metrics, as
paired counts per question: retrieval finds (D-030: recall@10 is 1) and recall@10,
for old 35, new 32 and header 4 apart. Gate A: finds gain at least 2 (net) on old
35, and no net loss on new 32 or on header 4. Stage 2 runs only if it passes.

Query vectors come from the disk cache only (OfflineOnly): no embedding call.
Uncached rerank calls are paced at one per 5 s; the cap is new calls + 3.
"""

from __future__ import annotations

import statistics
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from app.embedding.base import Embedder
from app.evaluation.answer_eval import COLLAPSE, CONFIG, PACE_S, RETRY_SLACK, STRATEGY
from app.evaluation.answer_metrics import HEADER_FIELD_IDS
from app.evaluation.golden import GoldenQuestion
from app.evaluation.retrieval_eval import Hit, multi_scores, require_dev, single_scores
from app.generation.cache import AnswerCache, CachedAnswerModel
from app.ingestion.store import Conn
from app.retrieval.rerank import POOL, TOP, build_rerank_prompt, rerank
from app.retrieval.service import RetrievalResult, RetrievedChunk, retrieve

SETS = ("old35", "new36")
SCOPES = ("old35", "new32", "header4")
GATE_OLD35_MIN_GAIN = 2


@dataclass
class PlannedRerank:
    question: GoldenQuestion
    set: str  # "old35" or "new36"
    baseline: RetrievalResult  # vector top 10: the current system
    pool: RetrievalResult  # vector top 50 (collapse on)
    needs_call: bool  # False: cached, or an empty pool
    prompt_chars: int


def rerank_cap(new_calls: int) -> int:
    return new_calls + RETRY_SLACK if new_calls else 0


def plan_rerank(
    conn: Conn,
    embedder: Embedder,
    questions_by_set: Mapping[str, Sequence[GoldenQuestion]],
    cache: AnswerCache,
    model: CachedAnswerModel,
) -> list[PlannedRerank]:
    """Retrieve the baseline and the pool for every question; mark new calls. No sends."""
    out: list[PlannedRerank] = []
    for name in SETS:
        questions = questions_by_set.get(name, ())
        require_dev(questions)
        for q in sorted(questions, key=lambda x: x.id):
            base = retrieve(conn, embedder, q.question, STRATEGY, config=CONFIG, k=TOP,
                            collapse=COLLAPSE)  # fmt: skip
            pool = retrieve(conn, embedder, q.question, STRATEGY, config=CONFIG, k=POOL,
                            collapse=COLLAPSE)  # fmt: skip
            needs, chars = False, 0
            if pool.chunks:
                p = build_rerank_prompt(q.question, pool.chunks)
                chars = len(p.system) + len(p.user)
                needs = cache.get(model.key(p.system, p.user)) is None
            out.append(PlannedRerank(q, name, base, pool, needs, chars))
    return out


def _hits(chunks: Sequence[RetrievedChunk]) -> list[Hit]:
    return [
        Hit(str(c.chunk_id), c.accident_number, c.chunk_index, c.text, c.score, c.similarity)
        for c in chunks
    ]


def scores(q: GoldenQuestion, chunks: Sequence[RetrievedChunk]) -> dict[str, Any]:
    """D-030 recall@10 and finds (recall@10 == 1); None for an unanswerable question."""
    if q.type == "single":
        r = float(single_scores(q, _hits(chunks))["recall@10"])
    elif q.type == "multi":
        r = float(multi_scores(q, _hits(chunks))["recall@10"])
    else:
        return {"recall@10": None, "finds": None}
    return {"recall@10": round(r, 4), "finds": r == 1.0}


def run_rerank(
    planned: Sequence[PlannedRerank],
    model: CachedAnswerModel,
    *,
    failed_attempts: Callable[[], Sequence[Any]] = lambda: (),
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = time.sleep,
    on_record: Callable[[dict[str, Any]], None] = lambda r: None,
) -> list[dict[str, Any]]:
    """Rerank every planned item in order. A cap, budget or quota stop raises
    ModelUnavailable; records made so far stay in `on_record`."""
    out: list[dict[str, Any]] = []
    last_send: float | None = None
    for p in planned:
        if p.needs_call:
            if last_send is not None:
                wait = PACE_S - (clock() - last_send)
                if wait > 0:
                    sleep(wait)
            last_send = clock()
        before = len(failed_attempts())
        o = rerank(model, p.question.question, p.pool.chunks, stop_on_unavailable=True)
        base_ids = [str(c.chunk_id) for c in p.baseline.chunks]
        pool_ids = [str(c.chunk_id) for c in p.pool.chunks]
        rk = o.ranking
        row: dict[str, Any] = {
            "id": p.question.id,
            "set": p.set,
            "type": p.question.type,
            "answerable": p.question.answerable,
            "pool_size": len(pool_ids),
            "pool_prefix_is_baseline": pool_ids[:TOP] == base_ids,
            "baseline_ids": base_ids,
            "reranked_ids": [str(c.chunk_id) for c in o.chunks],
            "picked": len(rk.picked) if rk else None,
            "unknown_labels": rk.unknown if rk else None,
            "repeated_labels": rk.repeated if rk else None,
            "extra_labels": rk.extra if rk else None,
            "fallback": o.fallback,
            "error": o.error,
            "raw_reply": o.reply.text if o.reply else None,
            "cached": o.reply.cached if o.reply else None,
            "latency_ms": o.latency_ms,
            "tokens_in": o.reply.tokens_in if o.reply else None,
            "tokens_out": o.reply.tokens_out if o.reply else None,
            "prompt_chars": p.prompt_chars,
            "failed_attempts": [
                {"attempt": f.attempt, "cause": f.cause} for f in list(failed_attempts())[before:]
            ],
            "baseline": scores(p.question, p.baseline.chunks),
            "reranked": scores(p.question, o.chunks),
        }
        out.append(row)
        on_record(row)
    return out


# ---------------------------------------------------------------- metrics and gate A


def in_scope(records: Sequence[Mapping[str, Any]], scope: str) -> list[Mapping[str, Any]]:
    if scope == "old35":
        return [r for r in records if r["set"] == "old35"]
    new = [r for r in records if r["set"] == "new36"]
    if scope == "new32":
        return [r for r in new if r["id"] not in HEADER_FIELD_IDS]
    if scope == "header4":
        return [r for r in new if r["id"] in HEADER_FIELD_IDS]
    raise ValueError(f"unknown scope {scope!r}")


def scope_metrics(records: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    ans = [r for r in records if r["answerable"]]
    base = {r["id"] for r in ans if r["baseline"]["finds"]}
    rer = {r["id"] for r in ans if r["reranked"]["finds"]}
    gained, lost = sorted(rer - base), sorted(base - rer)
    fallbacks: dict[str, int] = {}
    for r in records:
        if r["fallback"]:
            fallbacks[r["fallback"]] = fallbacks.get(r["fallback"], 0) + 1
    return {
        "questions": len(records),
        "answerable": len(ans),
        "finds": {
            "baseline": len(base),
            "reranked": len(rer),
            "gained": gained,
            "lost": lost,
            "net": len(gained) - len(lost),
        },
        "recall@10_sum": {
            "baseline": round(sum(r["baseline"]["recall@10"] for r in ans), 4),
            "reranked": round(sum(r["reranked"]["recall@10"] for r in ans), 4),
        },
        "recall@10_changed": {
            "up": sorted(
                r["id"] for r in ans if r["reranked"]["recall@10"] > r["baseline"]["recall@10"]
            ),
            "down": sorted(
                r["id"] for r in ans if r["reranked"]["recall@10"] < r["baseline"]["recall@10"]
            ),
        },  # fmt: skip
        "fallbacks": fallbacks,
        "labels": {
            k: sum(r[k] or 0 for r in records)
            for k in ("unknown_labels", "repeated_labels", "extra_labels")
        },
    }


def calls_summary(records: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    sent = [r for r in records if r["cached"] is False and r["latency_ms"] is not None]
    lat = [float(r["latency_ms"]) for r in sent]
    tin = [int(r["tokens_in"]) for r in records if r["tokens_in"] is not None]
    tout = [int(r["tokens_out"]) for r in records if r["tokens_out"] is not None]
    return {
        "calls_measured": len(sent),
        "latency_ms": {
            "median": round(statistics.median(lat), 1) if lat else None,
            "max": max(lat) if lat else None,
        },
        "tokens_in": {"mean": round(statistics.mean(tin)) if tin else None,
                      "max": max(tin) if tin else None},
        "tokens_out": {"mean": round(statistics.mean(tout)) if tout else None,
                       "max": max(tout) if tout else None},
        "pool_size_min": min((r["pool_size"] for r in records), default=None),
        "pool_prefix_is_baseline": sum(bool(r["pool_prefix_is_baseline"]) for r in records),
    }  # fmt: skip


def gate_a(by_scope: Mapping[str, Mapping[str, Any]]) -> dict[str, Any]:
    """Owner's choice A (D-030b): old 35 net finds >= 2; new 32 and header 4 net >= 0."""
    old = by_scope["old35"]["finds"]["net"]
    n32 = by_scope["new32"]["finds"]["net"]
    h4 = by_scope["header4"]["finds"]["net"]
    reasons = []
    if old < GATE_OLD35_MIN_GAIN:
        reasons.append(f"old35 net finds {old:+d} (needs at least +{GATE_OLD35_MIN_GAIN})")
    if n32 < 0:
        reasons.append(f"new32 net finds {n32:+d} (a loss)")
    if h4 < 0:
        reasons.append(f"header4 net finds {h4:+d} (a loss)")
    return {"passed": not reasons, "reasons": reasons}


def compute(records: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    by_scope = {s: scope_metrics(in_scope(records, s)) for s in SCOPES}
    return {"scopes": by_scope, "calls": calls_summary(records), "gate_a": gate_a(by_scope)}


def report_lines(result: Mapping[str, Any]) -> list[str]:
    lines: list[str] = []
    for scope, m in result["scopes"].items():
        f, r = m["finds"], m["recall@10_sum"]
        lines += [
            f"\n-- {scope} ({m['questions']} questions, {m['answerable']} answerable)",
            f"  retrieval finds: vector {f['baseline']}/{m['answerable']}, reranked "
            f"{f['reranked']}/{m['answerable']}; gained {f['gained']}, lost {f['lost']}, "
            f"net {f['net']:+d}",
            f"  recall@10 sum: vector {r['baseline']}, reranked {r['reranked']}; "
            f"up {m['recall@10_changed']['up']}, down {m['recall@10_changed']['down']}",
            f"  fallbacks {m['fallbacks'] or 0}; labels {m['labels']}",
        ]
    c, g = result["calls"], result["gate_a"]
    lines += [
        f"\nCalls measured {c['calls_measured']}: latency median {c['latency_ms']['median']} ms, "
        f"max {c['latency_ms']['max']} ms; tokens in mean {c['tokens_in']['mean']}, max "
        f"{c['tokens_in']['max']}; tokens out mean {c['tokens_out']['mean']}, max "
        f"{c['tokens_out']['max']}; smallest pool {c['pool_size_min']}; pool top 10 equal to "
        f"the vector baseline in {c['pool_prefix_is_baseline']} questions.",
        f"Gate A (D-030b): {'PASS' if g['passed'] else 'FAIL'}"
        + (f": {'; '.join(g['reasons'])}" if g["reasons"] else ""),
    ]
    return lines
