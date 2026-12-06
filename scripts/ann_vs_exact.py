"""HNSW versus exact vector search: overlap@k and latency. 0 API calls.

Queries are STORED chunk vectors (no embedding requests), searched with both
paths of app.retrieval.vector.vector_search:

    cd backend && uv run python ../scripts/ann_vs_exact.py --queries 50

overlap@k = |HNSW top-k  intersect  exact top-k| / k, averaged over queries.
Caveats: chunk vectors are not question vectors; and on a few hundred chunks
both paths are fast and HNSW is nearly exact, so a small corpus proves NOTHING
about a large one. Conclusions wait for the Step 6 corpus (D-022, D-024).
"""

from __future__ import annotations

import argparse
import statistics
import time

import psycopg

from app.config import get_settings
from app.ingestion.store import Conn
from app.retrieval.models import CHUNK_CONFIGS, ChunkConfig
from app.retrieval.vector import VectorIndex, vector_search


def stored_queries(conn: Conn, config: ChunkConfig, n: int) -> list[tuple[str, list[float]]]:
    rows = conn.execute(
        "SELECT embedding_model, embedding::text FROM chunks"
        " WHERE chunk_config = %s AND embedding IS NOT NULL ORDER BY md5(id::text) LIMIT %s",
        (config, n),
    ).fetchall()
    return [(str(m), [float(x) for x in str(v).strip("[]").split(",")]) for m, v in rows]


def timed(
    conn: Conn, q: list[float], config: ChunkConfig, model: str, k: int, index: VectorIndex
) -> tuple[list[object], float]:
    start = time.perf_counter()
    hits = vector_search(conn, q, config=config, model_id=model, limit=k, index=index)
    return [h.chunk_id for h in hits], (time.perf_counter() - start) * 1000


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--queries", type=int, default=50)
    parser.add_argument("--k", type=int, nargs="+", default=[10, 50])
    args = parser.parse_args()
    with psycopg.connect(get_settings().database_url, autocommit=True) as conn:
        for config in CHUNK_CONFIGS:
            total = conn.execute(
                "SELECT count(*) FROM chunks WHERE chunk_config = %s AND embedding IS NOT NULL",
                (config,),
            ).fetchone()
            queries = stored_queries(conn, config, args.queries)
            if not queries:
                print(f"{config}: no embedded chunks")
                continue
            n_chunks = total[0] if total else 0
            print(f"\npreset {config}: {n_chunks} embedded chunks, {len(queries)} queries")
            for k in args.k:
                overlaps: list[float] = []
                ms: dict[str, list[float]] = {"hnsw": [], "exact": []}
                for model, q in queries:
                    exact, t_exact = timed(conn, q, config, model, k, "exact")
                    hnsw, t_hnsw = timed(conn, q, config, model, k, "hnsw")
                    ms["exact"].append(t_exact)
                    ms["hnsw"].append(t_hnsw)
                    overlaps.append(len(set(hnsw) & set(exact)) / max(len(exact), 1))
                hnsw_ms, exact_ms = statistics.median(ms["hnsw"]), statistics.median(ms["exact"])
                print(
                    f"  k={k:<3} overlap@k mean {statistics.mean(overlaps):.3f}"
                    f" (min {min(overlaps):.3f}) | median ms: hnsw {hnsw_ms:.2f},"
                    f" exact {exact_ms:.2f}"
                )
    print(
        "\nSmall corpus: these numbers are a smoke test, not a conclusion (D-024 waits for Step 6)."
    )


if __name__ == "__main__":
    main()
