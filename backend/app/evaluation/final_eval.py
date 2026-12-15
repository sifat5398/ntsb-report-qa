"""Day 4: the final test run of the product pipeline (D-030 pre-registration, D-032).

The 35 test questions, opened only through `final_questions()` (sha256 check), are run
3 times through the product with nothing changed in between. Each repeat r gets its
own cache entries (salt "repeat=r" in the rerank AND the answer cache key), so every
repeat is a real call, and a resume after a stop pays only for what is missing.

Two steps, like the dev (c2) stages:
1. rerank: for each repeat and question, the vector top 50 and the product's
   `rerank_retrieval()` (3 attempts; a stop ends the run instead of a fallback).
2. answer: the product's `answer()` itself, with its defaults (vector / small /
   collapse on / k = 10 / rerank on) and a rerank model that only reads the rerank
   cache (a miss stops the run). Nothing here re-implements the pipeline.
Then the judge (descriptive only) and the metrics, all from files on disk.

This module never prints or returns question, answer or chunk text in its reports.
"""

from __future__ import annotations

import hashlib
import json
import statistics
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final

from app.config import Settings
from app.corpus.manifest import REPO_ROOT
from app.embedding.base import Embedder
from app.embedding.gemini import DEFAULT_DIMENSIONS, DEFAULT_MODEL
from app.evaluation import answer_metrics as am
from app.evaluation import golden
from app.evaluation import judge as judge_module
from app.evaluation.answer_eval import (
    PACE_S,
    RETRY_SLACK,
    Planned,
    ReplyRecorder,
    build_judge_tasks,
    record,
    retrieval_finds,
)
from app.evaluation.golden import GoldenQuestion
from app.evaluation.groq import JUDGE_MAX_OUTPUT_TOKENS, settings_key
from app.evaluation.judge import FactTask, FaithTask
from app.evaluation.retrieval_eval import Hit, multi_scores, single_scores
from app.generation import prompt as prompt_module
from app.generation.answer import (
    DEFAULT_RERANK,
    DEFAULT_STRATEGY,
    answer,
    rerank_log,
)
from app.generation.cache import AnswerCache, CachedAnswerModel
from app.generation.output import ANSWER_SCHEMA, SCHEMA_VERSION
from app.generation.prompt import build_prompt
from app.ingestion.store import Conn
from app.retrieval import rerank as rerank_module
from app.retrieval.rerank import POOL, TOP, build_rerank_prompt, rerank_retrieval
from app.retrieval.service import RetrievalResult, retrieve

REPEATS: Final = 3
ANSWERABLE = ("single", "multi")
# The product defaults answer() uses; the run checks it calls answer() with them.
CONFIG: Final = "small"
COLLAPSE: Final = True
JUDGE_NOTE = "checked by Claude only, not by a human"
FREEZE_PATH = REPO_ROOT / "eval" / "freeze_day4.json"
# Code whose bytes are frozen: every backend module plus the Day 4 script.
FROZEN_GLOBS = ("backend/app/**/*.py", "scripts/eval_final.py")


def arm(repeat: int) -> str:
    return f"r{repeat}"


def salt(repeat: int) -> str:
    return f"repeat={repeat}"


def require_test(questions: Sequence[GoldenQuestion]) -> None:
    wrong = [q.id for q in questions if q.split != "test"]
    if wrong:
        raise ValueError(f"the Day 4 run is for the test split only; refused: {wrong}")


def cap_for(new_calls: int) -> int:
    return new_calls + RETRY_SLACK if new_calls else 0


def evidence_of(questions: Sequence[GoldenQuestion]) -> dict[str, list[str]]:
    return {q.id: [e.quote for e in q.evidence] for q in questions}


# ---------------------------------------------------------------- freeze


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def canonical(obj: Any) -> str:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"))


def frozen_files(root: Path = REPO_ROOT) -> dict[str, str]:
    files = sorted({p for g in FROZEN_GLOBS for p in root.glob(g) if p.is_file()})
    return {str(p.relative_to(root)): hashlib.sha256(p.read_bytes()).hexdigest() for p in files}


def freeze_values(
    settings: Settings, answer_settings: str, rerank_settings: str, root: Path = REPO_ROOT
) -> dict[str, Any]:
    """Everything the D-030 freeze list names, as values and sha256 hashes. No secrets:
    the keys are never read here."""
    return {
        "test_sha256": golden.TEST_SHA256,
        "retrieval": {
            "strategy": DEFAULT_STRATEGY,
            "config": CONFIG,
            "collapse": COLLAPSE,
            "k": TOP,
            "embedding_model": f"{DEFAULT_MODEL}@{DEFAULT_DIMENSIONS}",
            "embed_input": "with_context",
            "min_similarity": settings.refusal_min_similarity,
        },
        "rerank": {
            "default": DEFAULT_RERANK,
            "pool": POOL,
            "top": TOP,
            "schema_version": rerank_module.RERANK_SCHEMA_VERSION,
            "settings": rerank_settings,
            "system_prompt_sha256": sha256_text(rerank_module.RERANK_SYSTEM_PROMPT),
            "schema_sha256": sha256_text(canonical(rerank_module.RERANK_SCHEMA)),
        },
        "answer": {
            "model": settings.answer_model,
            "settings": answer_settings,
            "schema_version": SCHEMA_VERSION,
            "system_prompt_sha256": sha256_text(prompt_module.SYSTEM_PROMPT),
            "schema_sha256": sha256_text(canonical(ANSWER_SCHEMA)),
        },
        "judge": {
            "model": settings.judge_model,
            "settings": settings_key(),
            "max_output_tokens": JUDGE_MAX_OUTPUT_TOKENS,
            "faith_system_sha256": sha256_text(judge_module.FAITH_SYSTEM),
            "fact_system_sha256": sha256_text(judge_module.FACT_SYSTEM),
            "faith_schema_sha256": sha256_text(canonical(judge_module.FAITH_SCHEMA)),
            "fact_schema_sha256": sha256_text(canonical(judge_module.FACT_SCHEMA)),
        },
        "repeats": REPEATS,
        "files": frozen_files(root),
    }


def _short(v: Any) -> Any:
    return v[:12] if isinstance(v, str) and len(v) == 64 else v


def freeze_problems(expected: Mapping[str, Any], actual: Mapping[str, Any]) -> list[str]:
    """Every value that differs from the recorded freeze, as 'path: expected != actual'
    (file hashes shortened). Empty: the code and settings are the frozen ones."""
    problems: list[str] = []

    def walk(e: Any, a: Any, path: str) -> None:
        if isinstance(e, Mapping) and isinstance(a, Mapping):
            for key in sorted(set(e) | set(a)):
                walk(e.get(key), a.get(key), f"{path}.{key}" if path else str(key))
        elif e != a:
            problems.append(f"{path}: {_short(e)} != {_short(a)}")

    walk({k: v for k, v in expected.items() if k != "commit"}, actual, "")
    return problems


# ---------------------------------------------------------------- step 1: rerank


@dataclass
class PlannedRerank:
    repeat: int
    question: GoldenQuestion
    pool: RetrievalResult
    needs_call: bool
    pool_first10_is_k10: bool


def plan_rerank(
    conn: Conn,
    embedder: Embedder,
    questions: Sequence[GoldenQuestion],
    cache: AnswerCache,
    models: Mapping[int, CachedAnswerModel],
) -> list[PlannedRerank]:
    """For every repeat and question: the product's pool (vector top 50, small, collapse
    on) and whether the rerank call is new for that repeat. Also checks that the pool's
    first 10 are the vector k = 10 retrieval (the product fallback). No sends."""
    require_test(questions)
    out: list[PlannedRerank] = []
    pools: dict[str, tuple[RetrievalResult, bool]] = {}
    for q in sorted(questions, key=lambda x: x.id):
        pool = retrieve(conn, embedder, q.question, DEFAULT_STRATEGY, config=CONFIG, k=POOL,
                        collapse=COLLAPSE)  # fmt: skip
        k10 = retrieve(conn, embedder, q.question, DEFAULT_STRATEGY, config=CONFIG, k=TOP,
                       collapse=COLLAPSE)  # fmt: skip
        same = [c.chunk_id for c in pool.chunks[:TOP]] == [c.chunk_id for c in k10.chunks]
        pools[q.id] = (pool, same)
    for r in range(1, REPEATS + 1):
        for q in sorted(questions, key=lambda x: x.id):
            pool, same = pools[q.id]
            needs = False
            if pool.chunks:
                p = build_rerank_prompt(q.question, pool.chunks)
                needs = cache.get(models[r].key(p.system, p.user)) is None
            out.append(PlannedRerank(r, q, pool, needs, same))
    return out


def _paced(
    needs_call: bool, last: float | None, clock: Callable[[], float],
    sleep: Callable[[float], None],
) -> float | None:  # fmt: skip
    if not needs_call:
        return last
    if last is not None:
        wait = PACE_S - (clock() - last)
        if wait > 0:
            sleep(wait)
    return clock()


def run_rerank(
    planned: Sequence[PlannedRerank],
    models: Mapping[int, CachedAnswerModel],
    *,
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = time.sleep,
    on_record: Callable[[dict[str, Any]], None] = lambda r: None,
) -> list[dict[str, Any]]:
    """The product's rerank_retrieval() per planned item, with stop_on_unavailable: a
    cap, budget or provider stop raises (records so far stay in `on_record`)."""
    out: list[dict[str, Any]] = []
    last: float | None = None
    for p in planned:
        last = _paced(p.needs_call, last, clock, sleep)
        retrieval, o = rerank_retrieval(models[p.repeat], p.question.question, p.pool,
                                        stop_on_unavailable=True)  # fmt: skip
        row = {
            "repeat": p.repeat,
            "id": p.question.id,
            "type": p.question.type,
            "pool_size": len(p.pool.chunks),
            "vector_top10": [str(c.chunk_id) for c in p.pool.chunks[:TOP]],
            "pool_first10_is_k10": p.pool_first10_is_k10,
            "reranked_ids": [str(c.chunk_id) for c in retrieval.chunks],
            "fallback": o.fallback,
            "error": o.error,
            "picked": len(o.ranking.picked) if o.ranking else None,
            "unknown_labels": o.ranking.unknown if o.ranking else None,
            "repeated_labels": o.ranking.repeated if o.ranking else None,
            "latency_ms": o.latency_ms,
            "cached": o.reply.cached if o.reply else None,
            "tokens_in": o.reply.tokens_in if o.reply else None,
            "tokens_out": o.reply.tokens_out if o.reply else None,
        }
        out.append(row)
        on_record(row)
    return out


# ---------------------------------------------------------------- step 2: answer


@dataclass
class PlannedAnswer:
    repeat: int
    question: GoldenQuestion
    needs_call: bool


def plan_answers(
    conn: Conn,
    embedder: Embedder,
    questions: Sequence[GoldenQuestion],
    rerank_models: Mapping[int, CachedAnswerModel],
    answer_cache: AnswerCache,
    answer_models: Mapping[int, CachedAnswerModel],
) -> list[PlannedAnswer]:
    """Which answer calls are new, from the cached rerank replies (a missing one raises
    before any answer call: the rerank step must be complete). No sends."""
    require_test(questions)
    out: list[PlannedAnswer] = []
    for r in range(1, REPEATS + 1):
        for q in sorted(questions, key=lambda x: x.id):
            pool = retrieve(conn, embedder, q.question, DEFAULT_STRATEGY, config=CONFIG,
                            k=POOL, collapse=COLLAPSE)  # fmt: skip
            needs = False
            if pool.chunks:
                top, _ = rerank_retrieval(rerank_models[r], q.question, pool,
                                          stop_on_unavailable=True)  # fmt: skip
                p = build_prompt(q.question, top.chunks)
                needs = answer_cache.get(answer_models[r].key(p.system, p.user)) is None
            out.append(PlannedAnswer(r, q, needs))
    return out


def run_answers(
    conn: Conn,
    embedder: Embedder,
    planned: Sequence[PlannedAnswer],
    rerank_models: Mapping[int, CachedAnswerModel],
    answer_models: Mapping[int, CachedAnswerModel],
    *,
    min_similarity: float | None,
    failed_attempts: Callable[[], Sequence[Any]] = lambda: (),
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = time.sleep,
    on_record: Callable[[dict[str, Any]], None] = lambda r: None,
) -> list[dict[str, Any]]:
    """The product's answer() with its own defaults for every planned item."""
    out: list[dict[str, Any]] = []
    last: float | None = None
    for p in planned:
        last = _paced(p.needs_call, last, clock, sleep)
        recorder = ReplyRecorder(answer_models[p.repeat])
        before = len(failed_attempts())
        result = answer(conn, embedder, recorder, p.question.question,
                        rerank_model=rerank_models[p.repeat], rerank_stop_on_unavailable=True,
                        min_similarity=min_similarity)  # fmt: skip
        row = record(
            Planned(p.question, arm(p.repeat), TOP, result.retrieval, p.needs_call),
            result,
            list(failed_attempts())[before:],
            recorder.last,
        )
        row |= {"repeat": p.repeat, "rerank": rerank_log(result.rerank)}
        out.append(row)
        on_record(row)
    return out


# ---------------------------------------------------------------- judge


def final_judge_tasks(
    records: Sequence[dict[str, Any]], questions: Sequence[GoldenQuestion]
) -> list[FaithTask | FactTask]:
    """Test tasks (task ids "r1:G0xx:faith" ...): the dev judge's own task builder."""
    require_test(questions)
    return build_judge_tasks(records, questions)


# ---------------------------------------------------------------- metrics

Record = Mapping[str, Any]


def _scores(q: GoldenQuestion, hits: Sequence[Hit]) -> dict[str, Any]:
    if q.type == "single":
        s = single_scores(q, hits)
        return {k: s[k] for k in ("recall@3", "recall@5", "recall@10", "rr")}
    if q.type == "multi":
        s = multi_scores(q, hits)
        return {k: s[k] for k in ("recall@3", "recall@5", "recall@10")}
    return {}


def retrieval_block(
    questions: Sequence[GoldenQuestion],
    lists: Mapping[str, Sequence[str]],
    hits: Mapping[str, Hit],
) -> dict[str, Any]:
    """Recall@3/5/10 and MRR (singles), report-level recall (multi), finds (answerable)
    for one ranked list per question."""
    rows = {q.id: _scores(q, [hits[c] for c in lists[q.id]]) for q in questions}
    single = [q for q in questions if q.type == "single"]
    multi = [q for q in questions if q.type == "multi"]
    answerable = [q for q in questions if q.type in ANSWERABLE]
    found = [q.id for q in answerable if retrieval_finds(q, [hits[c] for c in lists[q.id]])]
    return {
        "single": {m: am.mean_ci([float(rows[q.id][m]) for q in single])
                   for m in ("recall@3", "recall@5", "recall@10", "rr")},
        "multi": {m: am.mean_ci([float(rows[q.id][m]) for q in multi])
                  for m in ("recall@3", "recall@5", "recall@10")},
        "finds": {"found": len(found), "answerable": len(answerable), "ids": sorted(found),
                  "not_ids": sorted(q.id for q in answerable if q.id not in found)},
    }  # fmt: skip


def rerank_block(rows: Sequence[Record]) -> dict[str, Any]:
    lat = [float(r["latency_ms"]) for r in rows if r["latency_ms"] is not None]
    tin = [int(r["tokens_in"]) for r in rows if r["tokens_in"] is not None]
    return {
        "questions": len(rows),
        "fallbacks": {k: sum(r["fallback"] == k for r in rows)
                      for k in ("bad_output", "model_error", "unavailable")},
        "unknown_labels": sum(r["unknown_labels"] or 0 for r in rows),
        "repeated_labels": sum(r["repeated_labels"] or 0 for r in rows),
        "pool_first10_is_k10": sum(bool(r["pool_first10_is_k10"]) for r in rows),
        "latency_ms": {"median": statistics.median(lat), "max": max(lat)} if lat else None,
        "tokens_in": {"mean": round(statistics.mean(tin), 1), "max": max(tin)} if tin else None,
    }  # fmt: skip


def _question_means(
    by_repeat: Mapping[int, Sequence[Record]], keep: Callable[[Record], bool],
    value: Callable[[Record], float | None],
) -> dict[str, Any]:  # fmt: skip
    """Each question's mean over the repeats, then the mean over questions with a
    bootstrap over questions (repeats do not shrink the interval)."""
    per_q: dict[str, list[float]] = {}
    for rows in by_repeat.values():
        for r in rows:
            if keep(r):
                v = value(r)
                if v is not None:
                    per_q.setdefault(r["id"], []).append(v)
    return am.mean_ci([sum(v) / len(v) for _, v in sorted(per_q.items())])


def _fact_share(judged: Mapping[str, Mapping[str, Any]], n_facts: Mapping[str, int]) \
        -> Callable[[Record], float | None]:  # fmt: skip
    def share(r: Record) -> float | None:
        if r["refused"]:
            return 0.0
        row = judged.get(f"{r['arm']}:{r['id']}:facts")
        if row is None or "verdicts" not in row:
            return None
        n = n_facts[r["id"]]
        return sum(bool(v["stated"]) for v in row["verdicts"]) / n if n else 0.0

    return share


def spread(by_repeat: Mapping[int, Sequence[Record]]) -> dict[str, Any]:
    status: dict[str, set[bool]] = {}
    tops: dict[str, set[tuple[str, ...]]] = {}
    texts: dict[str, set[str]] = {}
    for rows in by_repeat.values():
        for r in rows:
            status.setdefault(r["id"], set()).add(bool(r["refused"]))
            tops.setdefault(r["id"], set()).add(tuple(r["chunks"]))
            texts.setdefault(r["id"], set()).add(str(r["answer"]))
    return {
        "refused_status_changes_ids": sorted(i for i, s in status.items() if len(s) > 1),
        "top10_differs_questions": sum(len(t) > 1 for t in tops.values()),
        "answer_text_differs_questions": sum(len(t) > 1 for t in texts.values()),
    }


def _min_max(values: Sequence[float | int | None]) -> dict[str, Any]:
    vals = [v for v in values if v is not None]
    return {"values": list(values), "min": min(vals) if vals else None,
            "max": max(vals) if vals else None}  # fmt: skip


def compute_final(
    records: Sequence[Record],
    rerank_rows: Sequence[Record],
    questions: Sequence[GoldenQuestion],
    hits: Mapping[str, Hit],
    judged: Mapping[str, Mapping[str, Any]] | None,
    dev: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """The D-030 Day 4 metrics. `judged`: task id -> judge row (None: no judge yet).
    `dev`: {"records": dev old35 rerank records, "questions": dev questions,
    "judged": dev judge rows or None} for the side-by-side table."""
    require_test(questions)
    evidence = evidence_of(questions)
    n_facts = {q.id: len(q.expected_facts) for q in questions}
    by_repeat = {r: [x for x in records if x["repeat"] == r] for r in range(1, REPEATS + 1)}
    missing = [r for r, rows in by_repeat.items() if len(rows) != len(questions)]
    if missing:
        raise ValueError(f"repeats without one record per question: {missing}")
    per_repeat: dict[str, Any] = {}
    for r, rows in by_repeat.items():
        block = am.deterministic_metrics(rows, evidence)
        if judged is not None:
            block["judge"] = {"note": JUDGE_NOTE,
                              "facts": am.fact_metrics(rows, judged, n_facts),
                              "faithfulness": am.faith_metrics(rows, judged)}  # fmt: skip
        per_repeat[arm(r)] = block
    answerable = lambda x: bool(x["answerable"])  # noqa: E731
    unanswerable = lambda x: not x["answerable"]  # noqa: E731
    mean = {
        "cites_gold": _question_means(by_repeat, answerable,
                                      lambda x: float(am.cites_gold(x, evidence[x["id"]]))),
        "retrieval_finds": _question_means(by_repeat, answerable,
                                           lambda x: float(bool(x["retrieval_finds"]))),
        "refusal_accuracy": _question_means(by_repeat, lambda x: True,
                                            lambda x: float(x["answerable"] != x["refused"])),
        "false_refusal_rate": _question_means(by_repeat, answerable,
                                              lambda x: float(bool(x["refused"]))),
        "unanswerable_answered_rate": _question_means(by_repeat, unanswerable,
                                                      lambda x: float(not x["refused"])),
    }  # fmt: skip
    if judged is not None:
        mean["fact_coverage"] = _question_means(by_repeat, answerable, _fact_share(judged, n_facts))
    pr = list(per_repeat.values())
    ranges = {
        "cites_gold": _min_max([b["cites_gold"]["cites_gold"] for b in pr]),
        "retrieval_finds": _min_max([b["retrieval_finds"]["finds"] for b in pr]),
        "false_refusals": _min_max([len(b["refusals"]["false_refusals"]) for b in pr]),
        "unanswerable_answered": _min_max(
            [len(b["refusals"]["unanswerable_answered_ids"]) for b in pr]),
        "refusal_accuracy": _min_max([b["refusals"]["refusal_accuracy"]["mean"] for b in pr]),
        "citation_validity": _min_max([b["citations"]["validity"]["value"] for b in pr]),
        "invalid_citations": _min_max([b["citations"]["invalid"] for b in pr]),
    }  # fmt: skip
    if judged is not None:
        ranges["faithfulness"] = _min_max(
            [b["judge"]["faithfulness"]["faithfulness"]["value"] for b in pr])  # fmt: skip
        ranges["facts_stated"] = _min_max([b["judge"]["facts"]["facts_stated"] for b in pr])
    rr_by_repeat = {r: [x for x in rerank_rows if x["repeat"] == r]
                    for r in range(1, REPEATS + 1)}  # fmt: skip
    first = {x["id"]: x["vector_top10"] for x in rr_by_repeat[1]}
    retrieval = {
        "vector_top10": retrieval_block(questions, first, hits),
        "reranked_top10": {arm(r): retrieval_block(questions,
                                                   {x["id"]: x["reranked_ids"] for x in rows},
                                                   hits)
                           for r, rows in rr_by_repeat.items()},
    }  # fmt: skip
    out: dict[str, Any] = {
        "questions": len(questions),
        "answerable": sum(q.type in ANSWERABLE for q in questions),
        "expected_facts": sum(n_facts.values()),
        "per_repeat": per_repeat,
        "mean_over_repeats": mean,
        "range_over_repeats": ranges,
        "spread": spread(by_repeat),
        "retrieval": retrieval,
        "rerank": {arm(r): rerank_block(rows) for r, rows in rr_by_repeat.items()},
        "judge_note": JUDGE_NOTE,
    }
    if dev is not None:
        out["dev_side_by_side"] = side_by_side(dev, out)
    return out


def side_by_side(dev: Mapping[str, Any], test: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Dev old 35 (rerank, one run) next to test (mean of 3 repeats, min-max)."""
    dq = dev["questions"]
    drecs = dev["records"]
    d = am.deterministic_metrics(drecs, evidence_of(dq))
    m, rg = test["mean_over_repeats"], test["range_over_repeats"]
    g, f = d["cites_gold"], d["retrieval_finds"]
    rows = [
        ("answer cites gold evidence", f"{g['cites_gold']}/{g['answerable']}",
         m["cites_gold"], rg["cites_gold"]),
        ("retrieval finds", f"{f['finds']}/{f['answerable']}",
         m["retrieval_finds"], rg["retrieval_finds"]),
        ("refusal accuracy", d["refusals"]["refusal_accuracy"]["mean"],
         m["refusal_accuracy"], rg["refusal_accuracy"]),
        ("false refusals", len(d["refusals"]["false_refusals"]),
         m["false_refusal_rate"], rg["false_refusals"]),
        ("unanswerable answered", len(d["refusals"]["unanswerable_answered_ids"]),
         m["unanswerable_answered_rate"], rg["unanswerable_answered"]),
        ("citation validity", d["citations"]["validity"]["value"], None, rg["citation_validity"]),
    ]  # fmt: skip
    if dev.get("judged") is not None and "fact_coverage" in m:
        dj = dev["judged"]
        n_facts = {q.id: len(q.expected_facts) for q in dq}
        facts = am.fact_metrics(drecs, dj, n_facts)
        faith = am.faith_metrics(drecs, dj)
        rows += [
            (f"fact coverage ({JUDGE_NOTE})", facts["coverage_mean"], m["fact_coverage"],
             rg.get("facts_stated")),
            (f"faithfulness ({JUDGE_NOTE})", faith["faithfulness"], None, rg.get("faithfulness")),
        ]  # fmt: skip
    return [{"metric": a, "dev_old35_rerank": b, "test_mean": c, "test_range": e}
            for a, b, c, e in rows]  # fmt: skip


def _fmt(x: Any) -> str:
    if isinstance(x, Mapping) and "mean" in x:
        ci = x.get("ci95")
        return f"{x['mean']}" + (f" [{ci[0]}, {ci[1]}]" if ci else "")
    if isinstance(x, Mapping) and "value" in x:
        return str(x["value"])
    if isinstance(x, Mapping) and "min" in x:
        return f"{x['min']}-{x['max']}"
    return "-" if x is None else str(x)


def report_lines(result: Mapping[str, Any]) -> list[str]:
    """Aggregates and ids only (no question, answer or chunk text)."""
    lines = [f"Test: {result['questions']} questions, {result['answerable']} answerable, "
             f"{result['expected_facts']} expected facts; {REPEATS} repeats."]  # fmt: skip
    for name, b in result["per_repeat"].items():
        g, ref, cit, fin = b["cites_gold"], b["refusals"], b["citations"], b["retrieval_finds"]
        lines.append(
            f"  {name}: cites gold {g['cites_gold']}/{g['answerable']}; finds "
            f"{fin['finds']}/{fin['answerable']}; refusal accuracy "
            f"{ref['refusal_accuracy']['sum']}/{ref['questions']}; false refusals "
            f"{ref['false_refusals']}; unanswerable answered {ref['unanswerable_answered_ids']}; "
            f"invalid citations {cit['invalid']} of {cit['proposed']}"
        )
    lines.append("  mean over repeats (per-question means, bootstrap over questions):")
    for k, v in result["mean_over_repeats"].items():
        lines.append(f"    {k}: {_fmt(v)}")
    lines.append(f"  spread: {result['spread']}")
    lines.append(f"  rerank: {result['rerank']}")
    if "dev_side_by_side" in result:
        lines.append("  dev old35 (rerank, 1 run) | test mean [95% CI] | test min-max:")
        for row in result["dev_side_by_side"]:
            lines.append(f"    {row['metric']}: {_fmt(row['dev_old35_rerank'])} | "
                         f"{_fmt(row['test_mean'])} | {_fmt(row['test_range'])}")  # fmt: skip
    return lines
