"""Depth-50 look at the dev questions the baseline misses (read-only, zero API calls).

    cd backend && uv run python ../scripts/dev_miss_analysis.py > /tmp/dev_misses.json

Baseline: vector / small / collapse on (D-030). The misses are read from the committed
dev results file (answerable questions with recall@10 < 1 in the baseline run). For each,
the same search is rerun with k = 50 so ranks below 10 and section headings are visible;
its top 10 must equal the committed top 10, or the script stops. For every chunk of the
evidence report that holds at least one character of a quote, it prints the overlap and
the exact vector rank over all small chunks. For HYBRID_IDS it also reruns hybrid / small /
collapse on and lists the chunks ranked above the evidence chunk with their keyword stems.

Only dev questions are loaded (tuning_questions). Query vectors come from the disk cache
through an embedder that refuses to send; a cache miss stops the run. The database is
only read. Output: JSON on stdout. The labels in eval/results/retrieval_dev_misses_*.md
are written by hand from this output. Exit codes: 0 = done; 1 = a check failed.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from pathlib import Path
from typing import Any

import psycopg

from app.config import get_settings
from app.corpus.manifest import REPO_ROOT
from app.embedding.base import Embedder, EmbeddingError
from app.embedding.cache import CachedEmbedder, EmbeddingCache
from app.embedding.gemini import DEFAULT_DIMENSIONS, DEFAULT_MODEL
from app.evaluation.golden import GoldenQuestion, evidence_overlap, is_hit
from app.evaluation.retrieval_eval import OfflineOnly, load_dev_questions, require_dev
from app.ingestion.store import Conn, to_pgvector
from app.retrieval.keyword import keyword_search
from app.retrieval.service import RetrievedChunk, retrieve
from app.text_utils import normalize_ws

EXIT_OK, EXIT_FAILED = 0, 1
MODEL_ID = f"{DEFAULT_MODEL}@{DEFAULT_DIMENSIONS}"
DEPTH = 50
BASELINE = "vector/small/collapse_on"
HYBRID = "hybrid/small/collapse_on"
HYBRID_IDS = ("G001", "G016")  # found by the baseline, lost by hybrid (chosen by the owner)
DEFAULT_RESULTS = REPO_ROOT / "eval" / "results" / "retrieval_dev_with_context_2026-12-11.json"

_REPORT_CHUNKS = (
    "SELECT c.id, c.chunk_index, c.section, c.text, 1 - (c.embedding <=> %s::vector)"
    " FROM chunks c JOIN documents d ON d.id = c.document_id"
    " WHERE d.accident_number = %s AND c.chunk_config = 'small' AND c.embedding_model = %s"
    " ORDER BY c.chunk_index"
)
_HIGHER = (
    "SELECT count(*) FROM chunks WHERE chunk_config = 'small' AND embedding_model = %s"
    " AND 1 - (embedding <=> %s::vector) > %s"
)


class CheckFailed(Exception):
    pass


def brief(c: RetrievedChunk) -> dict[str, Any]:
    return {
        "rank": c.rank,
        "report": c.accident_number,
        "idx": c.chunk_index,
        "section": c.section,
        "cos": None if c.similarity is None else round(c.similarity, 4),
        "vrank": c.vector_rank,
        "krank": c.keyword_rank,
        "kscore": None if c.keyword_score is None else round(c.keyword_score, 2),
        "text150": normalize_ws(c.text)[:150],
    }


def committed_top10(results: dict[str, Any], run: str) -> dict[str, list[str]]:
    spec = next(r for r in results["runs"] if r["run"] == run)
    return {q["id"]: [c[0] for c in q["top10"]] for q in spec["questions"]}


def baseline_misses(results: dict[str, Any]) -> list[str]:
    spec = next(r for r in results["runs"] if r["run"] == BASELINE)
    return sorted(
        q["id"]
        for q in spec["questions"]
        if q["type"] in ("single", "multi") and q["recall@10"] < 1
    )


def evidence_detail(
    conn: Conn, q: GoldenQuestion, qv: list[float], chunks: list[RetrievedChunk]
) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for e in q.evidence:
        rank = next(
            (c.rank for c in chunks if c.accident_number == e.report and is_hit(e.quote, c.text)),
            None,
        )
        parts: list[dict[str, Any]] = []
        for cid, idx, section, text, cos in conn.execute(
            _REPORT_CHUNKS, (to_pgvector(qv), e.report, MODEL_ID)
        ).fetchall():
            overlap = evidence_overlap(e.quote, text)
            if overlap == 0:
                continue
            row = conn.execute(_HIGHER, (MODEL_ID, to_pgvector(qv), cos)).fetchone()
            parts.append(
                {
                    "idx": idx,
                    "section": section,
                    "overlap": overlap,
                    "hit": is_hit(e.quote, text),
                    "cos": round(float(cos), 4),
                    "exact_vector_rank_all_chunks": (int(row[0]) if row else 0) + 1,
                    "rank_in_collapsed_top50": next(
                        (c.rank for c in chunks if c.chunk_id == cid), None
                    ),
                }
            )
        out.append(
            {
                "report": e.report,
                "quote": e.quote,
                "quote_len": len(normalize_ws(e.quote)),
                "rank_top50": rank,
                "chunks_with_overlap": parts,
            }
        )
    return out


def hybrid_detail(
    conn: Conn, emb: Embedder, q: GoldenQuestion, committed: list[str]
) -> dict[str, Any]:
    chunks = retrieve(conn, emb, q.question, "hybrid", config="small", k=DEPTH, collapse=True)
    h = chunks.chunks
    if [str(c.chunk_id) for c in h[:10]] != committed:
        raise CheckFailed(f"{q.id}: hybrid top 10 differs from the committed results")
    e = q.evidence[0]
    ev = next((c for c in h if c.accident_number == e.report and is_hit(e.quote, c.text)), None)
    stems = {
        k.chunk_id: list(k.matched)
        for k in keyword_search(conn, q.question, config="small", limit=DEPTH).hits
    }
    above = [c for c in h if ev is None or c.rank < ev.rank]
    return {
        "hybrid_evidence": brief(ev) if ev else None,
        "hybrid_evidence_matched": stems.get(ev.chunk_id) if ev else None,
        "hybrid_above": [brief(c) | {"matched": stems.get(c.chunk_id)} for c in above],
    }


def analyse(conn: Conn, emb: Embedder, results: dict[str, Any]) -> dict[str, Any]:
    questions = {q.id: q for q in load_dev_questions()}
    require_dev(list(questions.values()))
    base_top = committed_top10(results, BASELINE)
    hyb_top = committed_top10(results, HYBRID)
    out: dict[str, Any] = {}
    for qid in [*baseline_misses(results), *HYBRID_IDS]:
        q = questions[qid]
        qv = emb.embed_query(q.question)
        chunks = retrieve(
            conn, emb, q.question, "vector", config="small", k=DEPTH, collapse=True
        ).chunks
        if [str(c.chunk_id) for c in chunks[:10]] != base_top[qid]:
            raise CheckFailed(f"{qid}: baseline top 10 differs from the committed results")
        row: dict[str, Any] = {
            "question": q.question,
            "type": q.type,
            "expected_reports": list(q.expected_reports),
            "top3": [brief(c) for c in chunks[:3]],
            "top10_reports": Counter(c.accident_number for c in chunks[:10]).most_common(),
            "evidence": evidence_detail(conn, q, qv, chunks),
        }
        if qid in HYBRID_IDS:
            row |= hybrid_detail(conn, emb, q, hyb_top[qid])
        out[qid] = row
    return out


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n\n")[0])
    parser.add_argument("--results", type=Path, default=DEFAULT_RESULTS)
    args = parser.parse_args(argv)
    results = json.loads(args.results.read_text(encoding="utf-8"))
    if results["meta"]["split"] != "dev":
        print("FAILED: the results file is not a dev run", file=sys.stderr)
        return EXIT_FAILED
    cache = EmbeddingCache()
    raw = CachedEmbedder(OfflineOnly(DEFAULT_MODEL, DEFAULT_DIMENSIONS), cache)
    try:
        with psycopg.connect(get_settings().database_url, autocommit=True) as conn:
            data = analyse(conn, Embedder(raw), results)
    except (CheckFailed, EmbeddingError) as exc:
        print(f"FAILED: {exc}", file=sys.stderr)
        return EXIT_FAILED
    finally:
        cache.close()
    if raw.misses:
        print(f"FAILED: {raw.misses} cache misses", file=sys.stderr)
        return EXIT_FAILED
    report = {"query_cache": {"hits": raw.hits, "misses": raw.misses, "api_calls": 0}, "q": data}
    print(json.dumps(report, indent=1, ensure_ascii=False, default=str))
    print(f"Query cache: hits {raw.hits}, misses 0; API calls: 0", file=sys.stderr)
    return EXIT_OK


if __name__ == "__main__":
    raise SystemExit(main())
