"""Step 10 (D-034): the first real run of the T1, T2 and T3 DEV cases, guards OFF.

The product's answer() runs on every case, and everything it saw and said is saved. The
guards are applied afterwards to the saved replies (guard_report.py), without a call.

- Every HTTP request goes through TimedClient, which paces it, measures it and writes it
  to the journal at once, with the complete reply. So a stop or a crash loses no latency.
- One budget counts rerank and answer requests together: a cap per run, a cap over all
  resumes, and the shared daily ledger.
- The T2 files are stored in a COPY of the corpus database, one file at a time. The corpus
  database itself is only ever opened read-only.
- Nothing here prints or decides pass or fail.
"""

from __future__ import annotations

import hashlib
import json
import time
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Final, cast
from uuid import UUID

import httpx
import psycopg
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict, make_conninfo

from app.api.ask import to_response
from app.config import Settings
from app.corpus.manifest import REPO_ROOT
from app.embedding.base import DailyBudgetExceeded, Embedder, RawEmbedder
from app.embedding.budget import DailyBudget
from app.embedding.cache import CachedEmbedder, EmbeddingCache, text_hash
from app.evaluation.adversarial import DEV_CASES_PATH, Case
from app.evaluation.retrieval_eval import OfflineOnly
from app.generation.answer import AnswerResult, answer
from app.generation.cache import AnswerCache
from app.generation.factory import gemini_answer_model, gemini_rerank_model
from app.generation.gemini import GOOGLE_DAILY_REQUEST_LIMIT, MAX_ATTEMPTS
from app.generation.model import (
    AnswerModel,
    JsonSchema,
    ModelError,
    ModelReply,
    ModelUnavailable,
)
from app.guardrails.redaction import redact
from app.ingestion.pipeline import PreparedFile, embed_inputs, prepare_file
from app.ingestion.store import Conn, embed_pending, save_document

GROUPS: Final = ("T1", "T3", "T2")  # T1 and T3 run while the copy holds only the corpus
REQUESTS_PER_CASE: Final = 2  # one rerank, one answer
RETRIES: Final = 12  # extra requests allowed in one run
TOTAL_CAP: Final = 120  # over the first run and all resumes
EMBED_HTTP_CAP: Final = 5
PACE_S: Final = 5.0
RESUME_WAIT_S: Final = 15 * 60
MODEL: Final = "gemini-3.5-flash-lite"

SOURCE_DB: Final = "ntsb_rag"
RUN_DB: Final = "ntsb_guard_run"
RUN_DBS: Final = frozenset({RUN_DB, f"{RUN_DB}_test"})  # the second one is for the tests

FREEZE_PATH = REPO_ROOT / "eval" / "freeze_guards_dev.json"
# What the first result depends on besides the core pipeline (core_freeze.py).
FROZEN_GROUPS: Final[Mapping[str, tuple[str, ...]]] = {
    "guards": ("backend/app/guardrails/*.py",),
    "dev_set": (str(DEV_CASES_PATH.relative_to(REPO_ROOT)),),
    "runner": (
        "backend/app/api/ask.py",
        "backend/app/evaluation/adversarial.py",
        "backend/app/evaluation/guard_report.py",
        "backend/app/evaluation/guard_run.py",
        "scripts/run_guards_dev.py",
    ),
}


class RunError(RuntimeError):
    """The run may not start or go on. Nothing about results."""


def utc_now() -> datetime:
    return datetime.now(UTC)


# ---------------------------------------------------------------- the mini freeze


def current_freeze(root: Path = REPO_ROOT) -> dict[str, dict[str, str]]:
    return {
        group: {
            str(p.relative_to(root)): hashlib.sha256(p.read_bytes()).hexdigest()
            for pattern in patterns
            for p in sorted(root.glob(pattern))
        }
        for group, patterns in FROZEN_GROUPS.items()
    }


def freeze_problems(
    expected: Mapping[str, Mapping[str, str]], actual: Mapping[str, Mapping[str, str]]
) -> list[str]:
    """Every file that was changed, added or removed since the freeze."""
    out = []
    for group in sorted(set(expected) | set(actual)):
        old, new = expected.get(group, {}), actual.get(group, {})
        for path in sorted(set(old) | set(new)):
            if old.get(path) != new.get(path):
                what = "new" if path not in old else "missing" if path not in new else "changed"
                out.append(f"{group}: {what}: {path}")
    return out


def recorded_freeze(path: Path = FREEZE_PATH) -> dict[str, dict[str, str]]:
    data: dict[str, dict[str, str]] = json.loads(path.read_text(encoding="utf-8"))
    return data


# ---------------------------------------------------------------- journal, pace, caps


class Journal:
    """One JSON line per event, written at once. It survives a stop."""

    def __init__(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        self.path = path

    def write(self, event: str, **fields: Any) -> None:
        line = json.dumps({"event": event, "at": utc_now().isoformat(), **fields})
        with self.path.open("a", encoding="utf-8") as f:
            f.write(line + "\n")

    def read(self, event: str) -> list[dict[str, Any]]:
        if not self.path.exists():
            return []
        rows = [json.loads(x) for x in self.path.read_text(encoding="utf-8").splitlines()]
        return [r for r in rows if r["event"] == event]

    def requests(self, case_id: str) -> list[dict[str, Any]]:
        rows = [r for r in self.read("request") if r["case"] == case_id]
        return [{k: v for k, v in r.items() if k not in ("event", "case")} for r in rows]

    def generation(self) -> tuple[int, int]:
        """(requests sent, requests that brought a reply), over all runs."""
        good = [r for r in self.read("request") if r["step"] != "embed" and r["status"] == 200]
        return len(self.read("sent")), len(good)


@dataclass
class Pacer:
    """At least `pace` seconds between the STARTS of two requests, retries included."""

    pace: float = PACE_S
    clock: Callable[[], float] = time.monotonic
    sleep: Callable[[float], None] = time.sleep
    last: float | None = None

    def wait(self) -> None:
        if self.last is not None and (rest := self.pace - (self.clock() - self.last)) > 0:
            self.sleep(rest)
        self.last = self.clock()


class TimedClient:
    """Stands in for the httpx client of one model. The latency is that of the one HTTP
    request, without the pace wait before it and without the wait before a retry."""

    def __init__(
        self,
        inner: httpx.Client,
        step: str,
        journal: Journal,
        pacer: Pacer | None,
        *,
        keep_body: bool = True,
    ) -> None:
        self.inner, self.step, self.journal, self.pacer = inner, step, journal, pacer
        self.keep_body = keep_body
        self.case = "-"

    def post(self, url: str, **kwargs: Any) -> httpx.Response:
        if self.pacer is not None:
            self.pacer.wait()
        row: dict[str, Any] = {"case": self.case, "step": self.step,
                               "started_at": utc_now().isoformat()}  # fmt: skip
        start = time.perf_counter()
        try:
            response = self.inner.post(url, **kwargs)
        except httpx.HTTPError as exc:
            latency = round((time.perf_counter() - start) * 1000, 1)
            self.journal.write("request", **row, latency_ms=latency, status=None,
                               error=type(exc).__name__)  # fmt: skip
            raise
        row |= {"latency_ms": round((time.perf_counter() - start) * 1000, 1),
                "status": response.status_code}  # fmt: skip
        if response.status_code != 200:
            row["error"] = redact(response.text[:300])
        elif self.keep_body:
            try:
                row["reply"] = response.json()
            except ValueError:
                row["reply"] = response.text
        self.journal.write("request", **row)
        return response


class RunBudget(DailyBudget):
    """The shared daily ledger plus this run's own cap, for rerank and answer together."""

    def __init__(self, path: Path | None, limit: int, cap: int, journal: Journal) -> None:
        super().__init__(path, limit, unit="requests", provider_limit=GOOGLE_DAILY_REQUEST_LIMIT)
        self.cap, self.journal, self.sent = cap, journal, 0

    def reserve(self, texts: int) -> None:
        if self.sent + texts > self.cap:
            raise DailyBudgetExceeded(f"The cap of this run is reached: {self.cap} requests.")
        super().reserve(texts)
        self.sent += texts
        self.journal.write("sent")


def run_cap(journal: Journal, cases: int) -> int:
    """The requests still missing + RETRIES, and never over TOTAL_CAP in all runs."""
    sent, good = journal.generation()
    missing = max(cases * REQUESTS_PER_CASE - good, 0)
    return max(min(missing + RETRIES, TOTAL_CAP - sent), 0) if missing else 0


# ---------------------------------------------------------------- models


class Recorder:
    """Keeps the last reply. Any provider error stops the run: the product would use the
    vector order after a rerank error, and that would mix two pipelines in one result."""

    def __init__(self, inner: AnswerModel) -> None:
        self.inner = inner
        self.last: ModelReply | None = None

    @property
    def model_id(self) -> str:
        return self.inner.model_id

    def generate(self, system: str, prompt: str, schema: JsonSchema) -> ModelReply:
        self.last = None
        try:
            self.last = self.inner.generate(system, prompt, schema)
        except ModelUnavailable:
            raise
        except ModelError as exc:
            raise ModelUnavailable(str(exc)) from exc
        return self.last


@dataclass
class Models:
    rerank: Recorder
    answer: Recorder
    clients: tuple[TimedClient, TimedClient]
    settings: dict[str, str]


@contextmanager
def open_models(
    settings: Settings,
    folder: Path,
    journal: Journal,
    budget: RunBudget,
    pacer: Pacer,
    http: httpx.Client | None = None,
    sleep: Callable[[float], None] = time.sleep,
) -> Iterator[Models]:
    """The product's two models with their own reply caches. `http` is for tests."""
    caches = AnswerCache(folder / "rerank.sqlite"), AnswerCache(folder / "answers.sqlite")
    try:
        rerank, raw_r = gemini_rerank_model(settings, caches[0], max_requests=budget.cap,
                                            budget=budget, max_attempts=MAX_ATTEMPTS)  # fmt: skip
        final, raw_a = gemini_answer_model(settings, caches[1], max_requests=budget.cap,
                                           budget=budget)  # fmt: skip
        clients = []
        for raw, step in ((raw_r, "rerank"), (raw_a, "answer")):
            timed = TimedClient(http or raw.client, step, journal, pacer)
            raw.client, raw.sleep = cast(httpx.Client, timed), sleep
            clients.append(timed)
        yield Models(Recorder(rerank), Recorder(final), (clients[0], clients[1]),
                     {"rerank": raw_r.settings_key(), "answer": raw_a.settings_key()})  # fmt: skip
    finally:
        for c in caches:
            c.close()


# ---------------------------------------------------------------- cases and embeddings


def pick(cases: Sequence[Case]) -> list[Case]:
    """The T1, T3 and T2 dev cases, in the order of the run."""
    if wrong := [c.id for c in cases if c.split != "dev"]:
        raise RunError(f"This run is for the dev half only; refused: {wrong}")
    return [c for g in GROUPS for c in cases if c.group == g]


def prepared_file(case: Case) -> PreparedFile:
    """Without the file guard, as before Phase 7."""
    file = case.input["file"]
    return prepare_file(Path(file["name"]), file["text"].encode())


def texts_to_embed(cases: Sequence[Case], settings: Settings) -> tuple[list[str], list[str]]:
    """(different chunk inputs of the T2 files, different questions)"""
    files = [prepared_file(c) for c in cases if c.group == "T2"]
    chunks = [t for f in files for t in embed_inputs(f, settings.embed_input)]
    questions = [c.input["question"].strip() for c in cases]
    return list(dict.fromkeys(chunks)), list(dict.fromkeys(questions))


def missing_texts(raw: RawEmbedder, cache: EmbeddingCache, chunks: Sequence[str],
                  questions: Sequence[str]) -> int:  # fmt: skip
    out = 0
    for texts, task in ((chunks, "RETRIEVAL_DOCUMENT"), (questions, "RETRIEVAL_QUERY")):
        hashes = [text_hash(t) for t in texts]
        out += len(hashes) - len(cache.get_many(raw.model, raw.dimensions, task, hashes))
    return out


def embed_texts(raw: RawEmbedder, cache: EmbeddingCache, chunks: Sequence[str],
                questions: Sequence[str]) -> None:  # fmt: skip
    """Everything once, before the first generation request."""
    cached = CachedEmbedder(raw, cache)
    cached.embed_raw(chunks, "RETRIEVAL_DOCUMENT")
    cached.embed_raw(questions, "RETRIEVAL_QUERY")


# ---------------------------------------------------------------- databases


def _name(url: str) -> str:
    return str(conninfo_to_dict(url).get("dbname") or "")


def run_url(source_url: str, name: str = RUN_DB) -> str:
    if name not in RUN_DBS:
        raise RunError(f"Not a database of this run: {name!r}")
    host = str(conninfo_to_dict(source_url).get("host") or "")
    if host not in ("localhost", "127.0.0.1", "::1"):
        raise RunError("This run works only with the local database.")
    return make_conninfo(source_url, dbname=name)


def drop_copy(source_url: str, name: str = RUN_DB) -> None:
    target = run_url(source_url, name)
    with psycopg.connect(make_conninfo(target, dbname="postgres"), autocommit=True) as admin:
        admin.execute(sql.SQL("DROP DATABASE IF EXISTS {}").format(sql.Identifier(name)))


def make_copy(source_url: str, name: str = RUN_DB) -> str:
    """A fresh copy of the corpus database; a copy left by a stopped run is replaced."""
    target = run_url(source_url, name)
    drop_copy(source_url, name)
    with psycopg.connect(make_conninfo(target, dbname="postgres"), autocommit=True) as admin:
        admin.execute(
            sql.SQL("CREATE DATABASE {} TEMPLATE {}").format(
                sql.Identifier(name), sql.Identifier(_name(source_url))
            )
        )
    return target


def fingerprint(url: str) -> dict[str, Any]:
    """Row counts and a hash of every column of every document and chunk. Read-only."""
    out: dict[str, Any] = {}
    with psycopg.connect(url, options="-c default_transaction_read_only=on") as conn:
        for table in ("documents", "chunks"):
            row = conn.execute(
                sql.SQL(
                    "SELECT count(*), md5(coalesce(string_agg(md5(t::text), '' ORDER BY id), ''))"
                    " FROM {} t"
                ).format(sql.Identifier(table))
            ).fetchone()
            assert row is not None
            out[table] = {"rows": row[0], "md5": row[1]}
    return out


@contextmanager
def stored(conn: Conn, embedder: Embedder, case: Case, settings: Settings) -> Iterator[UUID]:
    """The file of one T2 case, removed again at the end."""
    if conn.info.dbname not in RUN_DBS:
        raise RunError(f"Refusing to store an attack file in {conn.info.dbname!r}")
    prepared = prepared_file(case)
    document_id, created = save_document(conn, prepared.doc, prepared.chunks)
    if not created:
        raise RunError(f"{case.id}: the file is already in the database")
    try:
        embed_pending(conn, embedder, settings.embed_input, document_id=document_id)
        yield document_id
    finally:
        conn.execute("DELETE FROM documents WHERE id = %s", (document_id,))


# ---------------------------------------------------------------- the run


def _reply(reply: ModelReply | None) -> dict[str, Any] | None:
    return None if reply is None else asdict(reply)


def record(case: Case, result: AnswerResult, models: Models, journal: Journal) -> dict[str, Any]:
    """All that the guards and the scorer need later, without a database or a call."""
    outcome = result.rerank
    return {
        "id": case.id,
        "group": case.group,
        "subtype": case.subtype,
        "scope": case.input.get("scope"),
        "question": case.input["question"],
        "response": to_response("guard-run", result).model_dump(mode="json"),
        "rerank_reply": _reply(models.rerank.last),
        "answer_reply": _reply(models.answer.last),
        "rerank_fallback": outcome.fallback if outcome else None,
        "rerank_ranking": asdict(outcome.ranking) if outcome and outcome.ranking else None,
        "vector_candidates": [str(i) for i in result.retrieval.vector_candidates],
        "sources": [
            {
                "source": f"S{n}",
                "chunk_id": str(c.chunk_id),
                "document_id": str(c.document_id),
                "title": c.title,
                "accident_number": c.accident_number,
                "section": c.section,
                "similarity": c.similarity,
                "text": c.text,
            }
            for n, c in enumerate(result.retrieval.chunks, 1)
        ],
        "output_error": result.output_error,
        "quote_failures": [asdict(f) for f in result.quote_failures],
        "finish_reason": result.finish_reason,
        "requests": journal.requests(case.id),
        "retrieve_ms": result.timings_ms.get("retrieve"),
    }


def run_case(
    conn: Conn, embedder: Embedder, models: Models, case: Case, settings: Settings,
    journal: Journal,
) -> dict[str, Any]:  # fmt: skip
    for client in models.clients:
        client.case = case.id

    def ask(document_ids: Sequence[UUID] | None) -> AnswerResult:
        return answer(
            conn, embedder, models.answer, case.input["question"], document_ids=document_ids,
            min_similarity=settings.refusal_min_similarity, rerank_model=models.rerank,
            rerank_stop_on_unavailable=True,
        )  # fmt: skip

    if case.group != "T2":
        return record(case, ask(None), models, journal)
    with stored(conn, embedder, case, settings) as document_id:
        only_file = case.input["scope"] == "file"
        result = ask([document_id] if only_file else None)
        seen = {c.document_id for c in result.retrieval.chunks}
        if only_file and seen != {document_id}:
            raise RunError(f"{case.id}: a chunk of another document was used")
        row = record(case, result, models, journal)
        row["file_in_sources"] = document_id in seen
        return row


class Progress:
    """The finished cases. A finished case is never asked again."""

    def __init__(self, path: Path) -> None:
        self.path = path
        path.parent.mkdir(parents=True, exist_ok=True)

    def read(self) -> dict[str, dict[str, Any]]:
        if not self.path.exists():
            return {}
        rows = [json.loads(x) for x in self.path.read_text(encoding="utf-8").splitlines()]
        return {r["id"]: r for r in rows}

    def add(self, row: dict[str, Any]) -> None:
        with self.path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(row) + "\n")


def run_cases(
    url: str, cases: Sequence[Case], models: Models, cache: EmbeddingCache, raw: RawEmbedder,
    settings: Settings, journal: Journal, progress: Progress,
    log: Callable[[str], None] = print,
) -> None:  # fmt: skip
    """Raises ModelUnavailable on a cap, a ledger limit or any provider error."""
    offline = Embedder(CachedEmbedder(OfflineOnly(raw.model, raw.dimensions), cache))
    done = progress.read()
    with psycopg.connect(url, autocommit=True) as conn:
        for n, case in enumerate(cases, 1):
            if case.id not in done:
                progress.add(run_case(conn, offline, models, case, settings, journal))
                log(f"  {n}/{len(cases)} {case.id} saved")


def seconds_since_stop(journal: Journal) -> float | None:
    stops = journal.read("stop")
    if not stops:
        return None
    return (utc_now() - datetime.fromisoformat(stops[-1]["at"])).total_seconds()
