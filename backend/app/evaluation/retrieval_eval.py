"""Retrieval measurement on the DEV split (DECISIONS.md D-030). Zero API calls.

Runs: 3 strategies (vector, keyword, hybrid RRF k=60) x 2 presets (small, large),
each with collapse off and on: 12 runs, all through retrieve() with k = 10. Collapse
keeps chunks greedily, so the top 3 and top 5 are prefixes of the top 10.

Gold hits (D-030): a retrieved chunk HITS an evidence quote when it comes from the
quote's report and holds at least half of the quote's characters (golden.is_hit).
The rule looks at text, so every copy of a repeated passage (D-027) is a hit.

Per answerable question (k = 3, 5, 10):
  single  recall@k   share of the question's evidence quotes hit in the top k
          any@k      1 if at least one quote is hit in the top k, else 0
          rr         1 / rank of the first chunk hitting any quote; 0 if none in the top 10
  multi   recall@k   share of expected reports FOUND in the top k: a top-k chunk from the
                     report hits one of that report's evidence quotes (strict)
          lenient@k  share of expected reports with ANY chunk in the top k
Unanswerable questions are left out of these; nothing is thresholded here.

Logged for every dev question and run:
  top_cosine  the rank-1 cosine of the VECTOR run of the same preset (the same number
              in the keyword and hybrid runs of that preset; never recomputed from
              them). Rank 1 is never collapsed, so collapse does not change it.
  top_rrf     the rank-1 RRF score, hybrid runs only.
  chars@k     characters of the top-k chunk texts. Large chunks hold more text per
              slot, so recall@k of small and large is NOT directly comparable.

Ranges: 95% bootstrap percentile interval over questions, 10,000 resamples, fixed
seed. Only dev questions are accepted; the test split is never read here.
"""

from __future__ import annotations

import random
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any

from app.embedding.base import Embedder, EmbeddingError, TaskType, Vector
from app.evaluation.golden import GoldenQuestion, is_hit, tuning_questions
from app.ingestion.store import Conn, EmbedInputMode, coverage
from app.retrieval.dedup import DUPLICATE_JACCARD
from app.retrieval.fusion import RRF_K
from app.retrieval.models import CHUNK_CONFIGS, ChunkConfig
from app.retrieval.service import CANDIDATES, STRATEGIES, RetrievalResult, Strategy, retrieve

K = 10
KS = (3, 5, 10)
BOOTSTRAP_RESAMPLES = 10_000
BOOTSTRAP_SEED = 20261210


class OfflineOnly:
    """A RawEmbedder that never sends anything: put it under the disk cache so a cache
    miss stops the run instead of calling the API."""

    def __init__(self, model: str, dimensions: int) -> None:
        self.model = model
        self.dimensions = dimensions

    def embed_raw(self, texts: Sequence[str], task_type: TaskType) -> list[Vector]:
        raise EmbeddingError(
            f"{len(texts)} {task_type} text(s) not in the cache; this run makes no API calls"
        )


def load_dev_questions() -> list[GoldenQuestion]:
    """The questions this measurement may use: tuning_questions(), the dev split only."""
    return tuning_questions()


def require_dev(questions: Sequence[GoldenQuestion]) -> None:
    wrong = [q.id for q in questions if q.split != "dev"]
    if wrong:
        raise ValueError(f"retrieval tuning runs on dev only; refused: {wrong}")


# ---------------------------------------------------------------- one ranked list


@dataclass(frozen=True, slots=True)
class Hit:
    """One retrieved chunk, as the metrics need it."""

    chunk_id: str
    accident_number: str | None
    chunk_index: int
    text: str
    score: float
    similarity: float | None


def quote_ranks(q: GoldenQuestion, chunks: Sequence[Hit]) -> list[int | None]:
    """Per evidence quote: the rank (1 = best) of the first chunk hitting it, or None."""
    out: list[int | None] = []
    for e in q.evidence:
        rank = next(
            (
                i
                for i, c in enumerate(chunks, 1)
                if c.accident_number == e.report and is_hit(e.quote, c.text)
            ),
            None,
        )
        out.append(rank)
    return out


def _within(rank: int | None, k: int) -> bool:
    return rank is not None and rank <= k


def single_scores(q: GoldenQuestion, chunks: Sequence[Hit]) -> dict[str, Any]:
    ranks = quote_ranks(q, chunks)
    found = [r for r in ranks if r is not None]
    out: dict[str, Any] = {"quote_ranks": ranks}
    for k in KS:
        out[f"recall@{k}"] = sum(_within(r, k) for r in ranks) / len(ranks)
        out[f"any@{k}"] = float(any(_within(r, k) for r in ranks))
    out["rr"] = 1.0 / min(found) if found else 0.0
    return out


def multi_scores(q: GoldenQuestion, chunks: Sequence[Hit]) -> dict[str, Any]:
    ranks = quote_ranks(q, chunks)
    # report -> rank of the first chunk hitting one of ITS quotes
    strict: dict[str, int | None] = {rep: None for rep in q.expected_reports}
    for e, r in zip(q.evidence, ranks, strict=True):
        best = strict.get(e.report)
        if r is not None and (best is None or r < best):
            strict[e.report] = r
    lenient = {
        rep: next((i for i, c in enumerate(chunks, 1) if c.accident_number == rep), None)
        for rep in q.expected_reports
    }
    n = len(q.expected_reports)
    out: dict[str, Any] = {"report_ranks": strict, "report_ranks_lenient": lenient}
    for k in KS:
        out[f"recall@{k}"] = sum(_within(strict[rep], k) for rep in q.expected_reports) / n
        out[f"lenient@{k}"] = sum(_within(lenient[rep], k) for rep in q.expected_reports) / n
    return out


def chars_at(chunks: Sequence[Hit]) -> dict[str, int]:
    return {f"chars@{k}": sum(len(c.text) for c in chunks[:k]) for k in KS}


# ---------------------------------------------------------------- summaries


def bootstrap_ci(
    values: Sequence[float], resamples: int = BOOTSTRAP_RESAMPLES, seed: int = BOOTSTRAP_SEED
) -> tuple[float, float] | None:
    """95% percentile interval of the mean, resampling questions with replacement."""
    if not values:
        return None
    rng = random.Random(seed)
    n = len(values)
    means = sorted(sum(rng.choices(values, k=n)) / n for _ in range(resamples))
    return means[int(0.025 * resamples)], means[int(0.975 * resamples) - 1]


def summarize(values: Sequence[float]) -> dict[str, Any]:
    n = len(values)
    ci = bootstrap_ci(values)
    return {
        "n": n,
        "sum": round(sum(values), 4),
        "mean": round(sum(values) / n, 4) if n else None,
        "ci95": [round(ci[0], 4), round(ci[1], 4)] if ci else None,
    }


SINGLE_METRICS = [*(f"recall@{k}" for k in KS), *(f"any@{k}" for k in KS), "rr"]
MULTI_METRICS = [*(f"recall@{k}" for k in KS), *(f"lenient@{k}" for k in KS)]
CHAR_METRICS = [f"chars@{k}" for k in KS]


def summarize_run(rows: Sequence[dict[str, Any]]) -> dict[str, Any]:
    """Means for all dev and for dev without seen questions."""
    out: dict[str, Any] = {}
    for scope in ("all", "unseen"):
        group = [r for r in rows if scope == "all" or not r["seen"]]
        single = [r for r in group if r["type"] == "single"]
        multi = [r for r in group if r["type"] == "multi"]
        out[scope] = {
            "single": {m: summarize([r[m] for r in single]) for m in SINGLE_METRICS},
            "multi": {m: summarize([r[m] for r in multi]) for m in MULTI_METRICS},
            "chars_mean_all_questions": {
                m: round(sum(r[m] for r in group) / len(group), 1) if group else None
                for m in CHAR_METRICS
            },
        }
    return out


# ---------------------------------------------------------------- the 12 runs


@dataclass(frozen=True, slots=True)
class RunSpec:
    strategy: Strategy
    config: ChunkConfig
    collapse: bool

    @property
    def name(self) -> str:
        return f"{self.strategy}/{self.config}/collapse_{'on' if self.collapse else 'off'}"


RUNS: tuple[RunSpec, ...] = tuple(
    RunSpec(s, c, collapse) for c in CHUNK_CONFIGS for s in STRATEGIES for collapse in (False, True)
)

Retriever = Callable[[str, Strategy, ChunkConfig, bool], RetrievalResult]


def to_hits(result: RetrievalResult) -> list[Hit]:
    return [
        Hit(str(c.chunk_id), c.accident_number, c.chunk_index, c.text, c.score, c.similarity)
        for c in result.chunks
    ]


def question_row(
    q: GoldenQuestion, spec: RunSpec, chunks: Sequence[Hit], top_cosine: float | None
) -> dict[str, Any]:
    row: dict[str, Any] = {
        "id": q.id,
        "type": q.type,
        "unanswerable_kind": q.unanswerable_kind,
        "seen": q.seen,
        "top_cosine": top_cosine,
        "top_rrf": chunks[0].score if spec.strategy == "hybrid" and chunks else None,
        **chars_at(chunks),
        "top10": [[c.chunk_id, c.accident_number, c.chunk_index] for c in chunks],
    }
    if q.type == "single":
        row |= single_scores(q, chunks)
    elif q.type == "multi":
        row |= multi_scores(q, chunks)
    return row


def measure(questions: Sequence[GoldenQuestion], search: Retriever) -> list[dict[str, Any]]:
    """All 12 runs. `search(question, strategy, config, collapse)` returns retrieve()'s
    result with k = 10. The vector run of each preset goes first, to fix top_cosine."""
    require_dev(questions)
    ordered = sorted(questions, key=lambda q: q.id)
    out: list[dict[str, Any]] = []
    for config in CHUNK_CONFIGS:
        top_cos: dict[str, float | None] = {}
        for q in ordered:
            first = search(q.question, "vector", config, False).chunks
            top_cos[q.id] = first[0].similarity if first else None
        for spec in (r for r in RUNS if r.config == config):
            rows = [
                question_row(
                    q,
                    spec,
                    to_hits(search(q.question, spec.strategy, config, spec.collapse)),
                    top_cos[q.id],
                )
                for q in ordered
            ]
            out.append(
                {
                    "run": spec.name,
                    "strategy": spec.strategy,
                    "config": spec.config,
                    "collapse": spec.collapse,
                    "summary": summarize_run(rows),
                    "questions": rows,
                }
            )
    return out


def readiness_problems(conn: Conn, model_id: str, mode: EmbedInputMode) -> list[str]:
    """Step 0, read-only: every chunk of both presets must be embedded with this model
    from this input mode. Anything else would need an ingest, which calls the API."""
    cov = coverage(conn, model_id, mode)
    problems = [f"preset {c} missing from the database" for c in CHUNK_CONFIGS if c not in cov]
    problems += [
        f"preset {c}: {done} of {total} chunks embedded with {model_id} + {mode}"
        for c, (done, total) in cov.items()
        if done != total or total == 0
    ]
    return problems


def db_retriever(conn: Conn, embedder: Embedder) -> Retriever:
    def search(
        question: str, strategy: Strategy, config: ChunkConfig, collapse: bool
    ) -> RetrievalResult:
        return retrieve(conn, embedder, question, strategy, config=config, k=K, collapse=collapse)

    return search


SETTINGS: dict[str, Any] = {
    "k": K,
    "ks": list(KS),
    "candidates_per_search": CANDIDATES,
    "rrf_k": RRF_K,
    "collapse_jaccard": DUPLICATE_JACCARD,
    "index": "auto",
    "bootstrap": {
        "resamples": BOOTSTRAP_RESAMPLES,
        "seed": BOOTSTRAP_SEED,
        "interval": "95% percentile",
    },
    "note": (
        "Large chunks cover more text per top-k slot, so recall@k of small and large is not "
        "directly comparable; see chars@k. top_cosine is the vector run's rank-1 cosine for "
        "the same preset, logged unchanged in every run of that preset."
    ),
}
