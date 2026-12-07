"""The ingest command end to end: real Postgres, no network.

Embedders are always INJECTED (FakeEmbedder, or GeminiEmbedder on a mock
transport with a fake key), so the real key in backend/.env is never used.
"""

import json
import re
from collections.abc import Callable, Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import psycopg
import pytest

from app.corpus.manifest import ManifestEntry, write_manifest
from app.embedding.base import EmbeddingError, RawEmbedder
from app.embedding.budget import DailyBudget
from app.embedding.fake import FakeEmbedder
from app.embedding.gemini import GeminiEmbedder
from app.embedding.ratelimit import RateLimiter
from app.ingestion.cli import EXIT_FAILED, EXIT_OK, EXIT_STOPPED, main

pytestmark = pytest.mark.integration

FAKE_KEY = "fake-key-SHOULD-NEVER-BE-PRINTED-42"
REPORT = """Analysis

The pilot reported that the engine lost power during cruise flight near N97HA's home airport.

Probable Cause and Findings

The National Transportation Safety Board determines the probable cause of this accident to be
a total loss of engine power due to fuel exhaustion.
"""


@pytest.fixture
def files(tmp_path: Path) -> Path:
    folder = tmp_path / "reports"
    folder.mkdir()
    (folder / "XYZ99FA001.txt").write_text(REPORT)
    (folder / "notes.md").write_text("# Weather\n\nVisual conditions.\n\n# Wreckage\n\nWing off.")
    return folder


@pytest.fixture
def conn(migrated_db: str) -> Iterator[psycopg.Connection[tuple[object, ...]]]:
    with psycopg.connect(migrated_db, autocommit=True) as c:
        yield c


def run(
    db: str,
    tmp_path: Path,
    *args: str,
    factory: Callable[[int, DailyBudget], RawEmbedder] | None = None,
    answer: str = "yes",
    budget: DailyBudget | None = None,
) -> int:
    return main(
        ["--embed-input", "with_context", *args],
        raw_factory=factory or (lambda cap, budget: FakeEmbedder()),
        cache_path=tmp_path / "cache.sqlite",
        database_url=db,
        ask=lambda prompt: answer,
        budget=budget or DailyBudget(tmp_path / "usage.sqlite"),
    )


def scalar(conn: psycopg.Connection[tuple[object, ...]], query: str) -> object:
    row = conn.execute(query.encode()).fetchone()
    assert row is not None
    return row[0]


def count(conn: psycopg.Connection[tuple[object, ...]], query: str) -> int:
    return int(str(scalar(conn, query)))


def test_first_run_embeds_everything_and_rerun_costs_nothing(
    migrated_db: str,
    conn: psycopg.Connection[tuple[object, ...]],
    files: Path,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    fakes: list[FakeEmbedder] = []

    def factory(cap: int, budget: DailyBudget) -> RawEmbedder:
        fakes.append(FakeEmbedder())
        return fakes[-1]

    assert run(migrated_db, tmp_path, str(files), factory=factory) == EXIT_OK
    first = capsys.readouterr().out
    assert run(migrated_db, tmp_path, str(files), factory=factory) == EXIT_OK
    second = capsys.readouterr().out
    print(f"\n--- first run ---\n{first}--- second run ---\n{second}")

    assert count(conn, "SELECT count(*) FROM documents WHERE status = 'ready'") == 2
    assert count(conn, "SELECT count(*) FROM chunks WHERE embedding IS NULL") == 0
    assert fakes[0].requests > 0
    assert fakes[1].requests == 0
    assert second.count("already ingested (status: ready)") == 2
    assert "Nothing to embed" in second
    acc = scalar(conn, "SELECT accident_number FROM documents WHERE title = 'XYZ99FA001'")
    assert acc == "XYZ99FA001"


def test_bad_files_are_reported_skipped_and_leave_no_rows(
    migrated_db: str,
    conn: psycopg.Connection[tuple[object, ...]],
    files: Path,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    (files / "empty.txt").write_text("   \n")
    (files / "latin1.txt").write_bytes("Caf\xe9 report".encode("latin-1"))
    (files / "broken.pdf").write_bytes(b"%PDF-1.4 not really a pdf")
    code = run(migrated_db, tmp_path, str(files))
    out = capsys.readouterr().out
    print("\n" + out)
    assert code == EXIT_FAILED
    assert out.count("FAILED") == 3
    assert count(conn, "SELECT count(*) FROM documents") == 2  # the good files still went in
    assert count(conn, "SELECT count(*) FROM documents WHERE status = 'ready'") == 2


def test_same_content_under_another_name_is_not_ingested_twice(
    migrated_db: str,
    conn: psycopg.Connection[tuple[object, ...]],
    files: Path,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    (files / "copy_of_report.txt").write_text(REPORT)
    run(migrated_db, tmp_path, str(files))
    assert "already ingested" in capsys.readouterr().out
    assert count(conn, "SELECT count(*) FROM documents") == 2


def test_dry_run_and_no_embed_never_call_the_embedder(
    migrated_db: str,
    conn: psycopg.Connection[tuple[object, ...]],
    files: Path,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    def must_not_be_called(cap: int, budget: DailyBudget) -> RawEmbedder:
        raise AssertionError("embedder created")

    assert run(migrated_db, tmp_path, str(files), "--dry-run", factory=must_not_be_called) == 0
    dry = capsys.readouterr().out
    assert count(conn, "SELECT count(*) FROM documents") == 0
    assert "DRY RUN" in dry and "HTTP calls:" in dry and "TEXTS to send:" in dry

    assert run(migrated_db, tmp_path, str(files), "--no-embed", factory=must_not_be_called) == 0
    assert count(conn, "SELECT count(*) FROM chunks WHERE embedding IS NULL") == count(
        conn, "SELECT count(*) FROM chunks"
    )
    assert count(conn, "SELECT count(*) FROM documents WHERE status = 'processing'") == 2


def test_answering_no_sends_nothing_and_keeps_chunks(
    migrated_db: str,
    conn: psycopg.Connection[tuple[object, ...]],
    files: Path,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    fake = FakeEmbedder()
    code = run(migrated_db, tmp_path, str(files), factory=lambda cap, budget: fake, answer="no")
    assert code == EXIT_STOPPED
    assert fake.requests == 0
    assert "Cancelled" in capsys.readouterr().out
    assert count(conn, "SELECT count(*) FROM chunks") > 0


# --- the real GeminiEmbedder code path, on a mock transport ---------------------


def mock_gemini(
    requests_seen: list[int], status: int = 200
) -> Callable[[int, DailyBudget], RawEmbedder]:
    def handler(request: httpx.Request) -> httpx.Response:
        texts = [r["content"]["parts"][0]["text"] for r in json.loads(request.content)["requests"]]
        requests_seen.append(len(texts))
        if status != 200:
            return httpx.Response(status, json={"error": {"message": f"bad key {FAKE_KEY}"}})
        vectors = [[1.0 + (len(t) + i) % 7 for i in range(768)] for t in texts]
        return httpx.Response(200, json={"embeddings": [{"values": v} for v in vectors]})

    def factory(cap: int, budget: DailyBudget) -> RawEmbedder:
        return GeminiEmbedder(
            FAKE_KEY,
            budget=budget,
            max_requests_per_run=cap,
            client=httpx.Client(transport=httpx.MockTransport(handler)),
            limiter=RateLimiter(sleep=lambda s: None),
        )

    return factory


def test_request_cap_stops_with_code_2_and_next_run_resumes(
    migrated_db: str,
    conn: psycopg.Connection[tuple[object, ...]],
    files: Path,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    seen: list[int] = []
    factory = mock_gemini(seen)
    code1 = run(
        migrated_db,
        tmp_path,
        str(files),
        "--max-requests",
        "1",
        "--batch-size",
        "2",
        factory=factory,
    )
    out1 = capsys.readouterr().out
    left = count(conn, "SELECT count(*) FROM chunks WHERE embedding IS NULL")
    requests_run1 = len(seen)
    code2 = run(migrated_db, tmp_path, str(files), "--batch-size", "2", factory=factory)
    out2 = capsys.readouterr().out
    print(f"\n--- run 1 (cap 1) ---\n{out1}--- run 2 ---\n{out2}texts per request: {seen}")
    assert code1 == EXIT_STOPPED
    assert "Request cap reached (1 per run)" in out1
    assert requests_run1 == 1  # the cap: exactly one HTTP request
    # The estimate printed before run 1 must equal what runs 1 + 2 really sent.
    assert "HTTP calls: 2 (" in out1
    assert len(seen) == 2
    assert 0 < left < count(conn, "SELECT count(*) FROM chunks")
    assert code2 == EXIT_OK
    assert count(conn, "SELECT count(*) FROM chunks WHERE embedding IS NULL") == 0
    assert sum(seen) == count(conn, "SELECT count(DISTINCT embed_hash) FROM chunks")
    assert FAKE_KEY not in out1 + out2


@pytest.mark.parametrize("status", [400, 403, 503])
def test_api_errors_never_print_the_key(
    migrated_db: str,
    files: Path,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    status: int,
) -> None:
    factory = mock_gemini([], status=status)

    def no_retry_sleep(cap: int, budget: DailyBudget) -> RawEmbedder:
        embedder = factory(cap, budget)
        assert isinstance(embedder, GeminiEmbedder)
        embedder.sleep = lambda s: None
        return embedder

    code = run(migrated_db, tmp_path, str(files), factory=no_retry_sleep)
    captured = capsys.readouterr()
    assert code == EXIT_FAILED
    assert "Embedding failed" in captured.out
    assert FAKE_KEY not in captured.out + captured.err


def test_missing_key_is_a_clear_error(
    migrated_db: str, files: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    def no_key(cap: int, budget: DailyBudget) -> RawEmbedder:
        raise EmbeddingError("GEMINI_API_KEY is not set (put it in backend/.env).")

    assert run(migrated_db, tmp_path, str(files), factory=no_key) == EXIT_FAILED
    assert "GEMINI_API_KEY is not set" in capsys.readouterr().out


def printed(label: str, out: str) -> int:
    match = re.search(rf"{label}: (\d+)", out)
    assert match, f"{label!r} not printed"
    return int(match.group(1))


def test_printed_text_count_equals_the_texts_actually_sent(
    migrated_db: str, files: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    seen: list[int] = []  # texts in each HTTP call the mock received
    budget = DailyBudget(tmp_path / "usage.sqlite")
    code = run(
        migrated_db,
        tmp_path,
        str(files),
        "--batch-size",
        "3",
        factory=mock_gemini(seen),
        budget=budget,
    )
    out = capsys.readouterr().out
    print(f"\n{out}texts per HTTP call: {seen}")
    assert code == EXIT_OK
    assert printed("TEXTS to send", out) == sum(seen) == printed("texts sent", out)
    assert printed("HTTP calls", out) == len(seen) == printed("HTTP calls sent", out)
    assert f"0 used + {sum(seen)} = {sum(seen)} of 900 texts" in out
    assert budget.used_today() == sum(seen)  # the ledger saw exactly the same texts


class Now:
    def __init__(self, at: datetime) -> None:
        self.at = at

    def __call__(self) -> datetime:
        return self.at


def test_daily_budget_stops_with_code_2_and_the_next_day_resumes(
    migrated_db: str,
    conn: psycopg.Connection[tuple[object, ...]],
    files: Path,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    seen: list[int] = []
    ledger = tmp_path / "usage.sqlite"
    now = Now(datetime(2026, 12, 7, 20, 0, tzinfo=UTC))
    args = (str(files), "--batch-size", "2")

    day1 = DailyBudget(ledger, 3, now=now)
    code1 = run(migrated_db, tmp_path, *args, factory=mock_gemini(seen), budget=day1)
    out1 = capsys.readouterr().out
    calls_day1 = len(seen)
    code_again = run(migrated_db, tmp_path, *args, factory=mock_gemini(seen), budget=day1)
    out_again = capsys.readouterr().out
    calls_after_rerun = len(seen)
    left = count(conn, "SELECT count(*) FROM chunks WHERE embedding IS NULL")

    now.at += timedelta(days=1)
    day2 = DailyBudget(ledger, 3, now=now)
    code2 = run(migrated_db, tmp_path, *args, factory=mock_gemini(seen), budget=day2)
    out2 = capsys.readouterr().out
    print(f"\n--- day 1 ---\n{out1}--- day 1 again ---\n{out_again}--- day 2 ---\n{out2}")

    assert code1 == EXIT_STOPPED and code_again == EXIT_STOPPED
    assert "NOTE: only 3 texts left today" in out1
    assert "Stopped (daily budget): Daily text budget reached: 2 of 3 texts" in out1
    assert "Run again after 2026-12-08 00:00 PST" in out1
    assert seen[:calls_day1] == [2]  # one call of 2 texts; the next (2 more) was refused
    assert calls_after_rerun == calls_day1  # the second run on day 1 sent nothing
    assert "HTTP calls sent: 0; texts sent: 0" in out_again
    assert left > 0
    assert code2 in (EXIT_OK, EXIT_STOPPED)  # day 2 continues where day 1 stopped
    assert count(conn, "SELECT count(*) FROM chunks WHERE embedding IS NULL") < left
    assert day2.used_today() == sum(seen[calls_day1:]) <= 3


def manifest_for_xyz(path: Path, title: str, url: str) -> Path:
    write_manifest(
        path,
        [
            ManifestEntry(
                accident_number="XYZ99FA001",
                title=title,
                event_date="2019-06-01",
                source_url=url,
                path="corpus/XYZ99FA001.pdf",
                sha256="0" * 64,
                bytes=1,
                page_count=1,
                format="new_template",
                fatal=True,
                aircraft_count=1,
                group="new_template/fatal",
                selection_rank=7,
                reason="test",
            )
        ],
    )
    return path


def test_manifest_on_an_ingested_document_updates_only_title_and_source_url(
    migrated_db: str,
    conn: psycopg.Connection[tuple[object, ...]],
    files: Path,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Same content_hash + different manifest metadata: no re-chunk, no re-embed (D-026)."""
    fakes: list[FakeEmbedder] = []

    def factory(cap: int, budget: DailyBudget) -> RawEmbedder:
        fakes.append(FakeEmbedder())
        return fakes[-1]

    assert run(migrated_db, tmp_path, str(files), factory=factory) == EXIT_OK
    assert fakes[0].requests > 0
    chunk_rows = "SELECT id, embedded_at, embed_hash, context FROM chunks ORDER BY id"
    before = conn.execute(chunk_rows.encode()).fetchall()
    capsys.readouterr()

    url = "https://data.ntsb.gov/carol-repgen/api/Aviation/ReportMain/GenerateNewestReport/1/pdf"
    manifest = manifest_for_xyz(tmp_path / "manifest.csv", "CESSNA 172, N1TS, Testville, AK", url)
    code = run(migrated_db, tmp_path, "--manifest", str(manifest), str(files), factory=factory)
    out = capsys.readouterr().out
    print("\n" + out)

    assert code == EXIT_OK
    assert fakes[1].requests == 0  # nothing embedded again
    after = conn.execute(chunk_rows.encode()).fetchall()
    assert len(after) == len(before) > 0  # no re-chunk
    assert after == before  # same chunks, same embedded_at, same embed_hash, same context
    doc = conn.execute(
        b"SELECT title, source_url, accident_number, status FROM documents"
        b" WHERE accident_number = 'XYZ99FA001'"
    ).fetchone()
    assert doc == ("CESSNA 172, N1TS, Testville, AK", url, "XYZ99FA001", "ready")
    assert "XYZ99FA001.txt: already ingested (status: ready), title and source_url updated" in out
    assert scalar(conn, "SELECT title FROM documents WHERE accident_number IS NULL") == "notes"

    capsys.readouterr()
    assert run(migrated_db, tmp_path, "--manifest", str(manifest), str(files)) == EXIT_OK
    assert "updated" not in capsys.readouterr().out  # same metadata again: nothing to do
