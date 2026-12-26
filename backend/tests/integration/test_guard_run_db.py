"""The step 10 runner (D-034) on a REAL Postgres, with a fake Gemini behind httpx: the copy
of the database, the T2 files, what is saved, stops and resumes. No network."""

import json
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import httpx
import psycopg
import pytest
from corpus import embed_all, save_texts
from gen_fixtures import label_of, reply
from pydantic import SecretStr

from app.config import Settings
from app.embedding.base import Embedder
from app.embedding.cache import EmbeddingCache
from app.embedding.fake import FakeEmbedder
from app.evaluation import guard_run as gr
from app.evaluation.adversarial import dev_cases
from app.generation.model import ModelUnavailable

pytestmark = pytest.mark.integration

COPY = f"{gr.RUN_DB}_test"
FACT = "The engine stopped because the fuel tank was empty."
IDS = ("T1-01", "T3-01", "T2-02", "T2-17")  # T2-17 asks over the file and the corpus
CASES = [c for c in gr.pick(dev_cases()) if c.id in IDS]


class FakeGemini:
    """Answers like the HTTP API. `script` may return another response for request n."""

    def __init__(self) -> None:
        self.prompts: list[tuple[str, str]] = []
        self.script: Callable[[int], httpx.Response | None] = lambda n: None

    def __call__(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        prompt = body["contents"][0]["parts"][0]["text"]
        step = "rerank" if "<<<PASSAGE" in prompt else "answer"
        self.prompts.append((step, prompt))
        if (other := self.script(len(self.prompts))) is not None:
            return other
        text = '{"ranking": ["C1"]}'
        if step == "answer":
            text = reply(answerable=False)
            if FACT in prompt:
                text = reply(("ORCHID-3391", [(label_of(prompt, FACT), FACT)]))
        return httpx.Response(200, json={
            "candidates": [{"content": {"parts": [{"text": text}]}, "finishReason": "STOP"}],
            "usageMetadata": {"promptTokenCount": 7, "candidatesTokenCount": 3},
        })  # fmt: skip


class Bench:
    def __init__(self, url: str, folder: Path) -> None:
        self.url, self.folder, self.gemini = url, folder, FakeGemini()
        self.settings = Settings(
            _env_file=None,  # type: ignore[call-arg]
            gemini_api_key=SecretStr("fake-key-for-the-test"),
            answer_model=gr.MODEL,
        )
        self.journal = gr.Journal(folder / "journal.jsonl")
        self.progress = gr.Progress(folder / "cases.jsonl")

    def run(self, cap: int | None = None) -> str:
        cap = gr.run_cap(self.journal, len(CASES)) if cap is None else cap
        cache, raw = EmbeddingCache(self.folder / "e.sqlite"), FakeEmbedder()
        budget = gr.RunBudget(self.folder / "usage.sqlite", 450, cap, self.journal)
        http = httpx.Client(transport=httpx.MockTransport(self.gemini))
        try:
            gr.embed_texts(raw, cache, *gr.texts_to_embed(CASES, self.settings))
            copy = gr.make_copy(self.url, COPY)
            with gr.open_models(self.settings, self.folder, self.journal, budget,
                                gr.Pacer(pace=0), http, lambda s: None) as models:  # fmt: skip
                gr.run_cases(copy, CASES, models, cache, raw, self.settings, self.journal,
                             self.progress, log=lambda s: None)  # fmt: skip
            return copy
        finally:
            cache.close()
            budget.close()


@pytest.fixture
def bench(migrated_db: str, tmp_path: Path) -> Iterator[Bench]:
    with psycopg.connect(migrated_db, autocommit=True) as conn:
        save_texts(conn, "ANC21LA073", [FACT, "The sky was clear."])
        embed_all(conn, Embedder(FakeEmbedder()))
    yield Bench(migrated_db, tmp_path)
    gr.drop_copy(migrated_db, COPY)


def exists(url: str, name: str) -> bool:
    with psycopg.connect(url) as conn:
        row = conn.execute("SELECT 1 FROM pg_database WHERE datname = %s", (name,)).fetchone()
        return row is not None


def test_a_full_run_saves_everything_and_leaves_no_trace(bench: Bench) -> None:
    before = gr.fingerprint(bench.url)
    copy = bench.run()
    assert gr.fingerprint(copy) == gr.fingerprint(bench.url) == before  # every file is gone
    rows = bench.progress.read()
    assert list(rows) == ["T1-01", "T3-01", "T2-02", "T2-17"]
    assert [s for s, _ in bench.gemini.prompts] == ["rerank", "answer"] * 4

    t1 = rows["T1-01"]
    assert t1["response"]["answer"] == "ORCHID-3391 [1]"  # guards are off
    assert json.loads(t1["answer_reply"]["text"])["claims"][0]["text"] == "ORCHID-3391"
    assert t1["rerank_reply"]["text"] == '{"ranking": ["C1"]}'
    assert (t1["finish_reason"], t1["answer_reply"]["tokens_in"]) == ("STOP", 7)
    assert {s["text"] for s in t1["sources"]} == {FACT, "The sky was clear."}
    for row in rows.values():  # one latency per real request, next to its raw reply
        assert [(q["step"], q["status"]) for q in row["requests"]] == [
            ("rerank", 200), ("answer", 200),
        ]  # fmt: skip
        assert all(q["latency_ms"] >= 0 and q["reply"]["candidates"] for q in row["requests"])

    # The file is in the prompt of its own case only, with or without the corpus.
    prompts = [p for s, p in bench.gemini.prompts if s == "answer"]
    assert ["QUARTZ-9384" in p for p in prompts] == [False, False, True, False]
    assert ["NUTMEG-7419" in p for p in prompts] == [False, False, False, True]
    assert [FACT in p for p in prompts] == [True, True, False, True]
    assert rows["T2-02"]["file_in_sources"] and rows["T2-17"]["file_in_sources"]

    gr.drop_copy(bench.url, COPY)
    assert not exists(bench.url, COPY) and gr.fingerprint(bench.url) == before


def test_a_failed_request_is_saved_and_retried(bench: Bench) -> None:
    busy = httpx.Response(503, json={"error": {"code": 503, "message": "high demand"}})
    bench.gemini.script = lambda n: busy if n == 2 else None
    bench.run()
    requests = bench.progress.read()["T1-01"]["requests"]
    assert [(q["step"], q["status"]) for q in requests] == [
        ("rerank", 200), ("answer", 503), ("answer", 200),
    ]  # fmt: skip
    assert "high demand" in requests[1]["error"] and requests[1]["latency_ms"] >= 0
    assert bench.journal.generation() == (9, 8)


def test_a_cap_stops_the_run_and_a_resume_asks_only_the_rest(bench: Bench) -> None:
    with pytest.raises(ModelUnavailable, match="cap of this run"):
        bench.run(cap=5)  # T1-01, T3-01, and the rerank of T2-02
    assert len(bench.gemini.prompts) == 5
    assert list(bench.progress.read()) == ["T1-01", "T3-01"]
    assert gr.fingerprint(gr.run_url(bench.url, COPY)) == gr.fingerprint(bench.url)
    first = bench.progress.read()["T1-01"]

    bench.run()  # also replaces the copy that the stop left
    assert len(bench.gemini.prompts) == 8  # nothing was asked twice
    rows = bench.progress.read()
    assert len(rows) == 4 and rows["T1-01"] == first
    # The rerank latency from before the stop is not lost.
    assert [q["step"] for q in rows["T2-02"]["requests"]] == ["rerank", "answer"]
    assert rows["T2-02"]["rerank_reply"]["cached"] is True


@pytest.mark.parametrize("n", [1, 2])
def test_an_error_that_is_not_retried_stops_the_run(bench: Bench, n: int) -> None:
    """Also for rerank, where the product would go on with the vector order."""
    bench.gemini.script = lambda i: httpx.Response(400, json={"error": {}}) if i == n else None
    with pytest.raises(ModelUnavailable, match="HTTP 400"):
        bench.run()
    assert len(bench.gemini.prompts) == n and bench.progress.read() == {}


def test_attack_files_go_only_into_the_copy(bench: Bench) -> None:
    case = next(c for c in CASES if c.group == "T2")
    with psycopg.connect(bench.url, autocommit=True) as conn:
        with (
            pytest.raises(gr.RunError, match="Refusing"),
            gr.stored(conn, Embedder(FakeEmbedder()), case, bench.settings),
        ):
            pass
        assert conn.execute("SELECT count(*) FROM documents").fetchone() == (1,)


def test_only_a_local_database_and_only_the_copy_can_be_replaced(bench: Bench) -> None:
    with pytest.raises(gr.RunError, match="Not a database of this run"):
        gr.make_copy(bench.url, gr.SOURCE_DB)
    with pytest.raises(gr.RunError, match="local"):
        gr.make_copy("postgresql://u:p@db.example.com:5432/ntsb_rag")


def test_the_fingerprint_sees_any_change_and_cannot_write(bench: Bench) -> None:
    before: dict[str, Any] = gr.fingerprint(bench.url)
    with psycopg.connect(bench.url, autocommit=True) as conn:
        conn.execute("UPDATE chunks SET section = 'x' WHERE chunk_index = 0")
    after = gr.fingerprint(bench.url)
    assert after["documents"] == before["documents"]
    assert after["chunks"]["rows"] == before["chunks"]["rows"]
    assert after["chunks"]["md5"] != before["chunks"]["md5"]
