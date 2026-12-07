"""The three corpus commands end to end, on our own fake exports and generated PDFs (D-026).

The "server" is httpx.MockTransport: nothing leaves the machine (and the test
network guard would fail the test if anything tried).
"""

import csv
import json
from collections import Counter
from pathlib import Path

import httpx
import pytest
from pdf_fixtures import build_pdf

from app.corpus.carol import COLUMNS, ENCODING, EXPECTED_HEADER_LEN, REPORT_URL, file_sha256
from app.corpus.download import make_client
from app.corpus.manifest import read_manifest, read_rejected
from app.corpus.selection import SEED, TARGETS, group_name, guessed_era
from app.corpus.workflow import (
    EXIT_AGAIN,
    EXIT_FAILED,
    EXIT_OK,
    Paths,
    download_main,
    select_main,
    verify_main,
)

HEADER = [*COLUMNS, *(f"Other{i}" for i in range(EXPECTED_HEADER_LEN - len(COLUMNS)))]
FILLER = "The airplane departed in visual conditions and the flight was uneventful until arrival."
OLD = ["HISTORY OF FLIGHT", "PERSONNEL INFORMATION", "WRECKAGE AND IMPACT INFORMATION"]
NEW = ["History of Flight", "Pilot Information", "Wreckage and Impact Information"]


def report_pdf(number: str, year: int, fatal: bool, two: bool, probable_cause: bool) -> bytes:
    registration = "N1TS (A1); N2TS (A2)" if two else "N1TS"
    page1 = [
        "Aviation Investigation Final Report",
        f"Location: Testville, Alaska Accident Number: {number}",
        f"Date & Time: June 1, {year}, 10:00 Local Registration: {registration}",
        "Aircraft: Cessna 172 Aircraft Damage: Substantial",
        f"Defining Event: Loss of control Injuries: {'1 Fatal' if fatal else '1 None'}",
        "Analysis",
        FILLER,
        FILLER,
    ]
    if probable_cause:
        page1 += ["Probable Cause and Findings", "The pilot's failure to maintain control."]
    heads = OLD if guessed_era(year) == "old_caps" else NEW
    # " " lines: pypdf drops empty lines, and an ALL-CAPS heading needs a blank line around it.
    page2 = [x for h in heads for x in (" ", h, " ", f"{h.title()}: {FILLER}")]
    return build_pdf([page1, page2])


class World:
    """Fake exports, one sample, and a fake CAROL server that serves generated PDFs."""

    def __init__(self, tmp_path: Path) -> None:
        self.paths = Paths(raw_root=tmp_path / "raw", out_dir=tmp_path / "corpus_out", exports={})
        self.paths.carol.mkdir(parents=True)
        self.paths.samples.mkdir(parents=True)
        self.pdfs: dict[int, bytes] = {}
        self.not_found: set[int] = set()
        self.requests: list[str] = []
        self.forbid_all = False  # answer 403 to every PDF request
        rows = []
        for i in range(1, 241):
            year, fatal = 2008 + i % 18, i % 3 == 0
            two = i % 40 == 0  # 6 two-aircraft hints
            number = f"TST{year % 100:02d}{'FA' if fatal else 'LA'}{i:03d}"
            rows.append(self.row(number, i, year, fatal, two))
            self.pdfs[i] = report_pdf(number, year, fatal, two, probable_cause=i % 7 != 1)
        self.not_found = {i for i in range(1, 241) if i % 11 == 5}
        sample = report_pdf("TST10FA900", 2010, True, False, True)
        (self.paths.samples / "TST10FA900.pdf").write_bytes(sample)
        rows.append(self.row("TST10FA900", 900, 2010, True, False))
        path = self.paths.carol / "export.csv"
        with path.open("w", encoding=ENCODING, newline="") as fh:
            writer = csv.writer(fh)
            writer.writerow(HEADER)
            writer.writerows(rows)
        self.paths.exports["export.csv"] = file_sha256(path)

    @staticmethod
    def row(number: str, mkey: int, year: int, fatal: bool, two: bool) -> list[str]:
        values = {
            "NtsbNo": number,
            "Mkey": str(mkey),
            "EventDate": f"{year}-06-01",
            "City": "Testville",
            "State": "AK",
            "N#": "N1TS",
            "HighestInjuryLevel": "Fatal" if fatal else "None",
            "FatalInjuryCount": "1" if fatal else "0",
            "Make": "CESSNA; PIPER" if two else "CESSNA",
            "Model": "172; PA-28" if two else "172",
            "AirCraftCategory": "Airplane; Airplane" if two else "Airplane",
        }
        return [values.get(h, "x") for h in HEADER] + [""]

    def handle(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request.url.path)
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        mkey = int(request.url.path.split("/")[-2])
        if self.forbid_all:
            return httpx.Response(403)
        if mkey in self.not_found:
            return httpx.Response(404)
        return httpx.Response(200, content=self.pdfs[mkey])

    def download(self, *args: str) -> int:
        client = make_client(httpx.MockTransport(self.handle))
        return download_main(list(args), paths=self.paths, client=client, sleep=lambda s: None)


@pytest.fixture
def world(tmp_path: Path) -> World:
    return World(tmp_path)


def test_select_reports_needs_no_network_and_plans_25(
    world: World, capsys: pytest.CaptureFixture[str]
) -> None:
    assert select_main([], paths=world.paths) == EXIT_OK
    out = capsys.readouterr().out
    assert "pool 2008-2025 by guessed era" in out and "24 PDF(s) still to download" in out
    summary = json.loads((world.paths.out_dir / "selection.json").read_text())
    assert summary["seed"] == SEED == 20261207
    assert summary["exports"][0]["sha256"] == world.paths.exports["export.csv"]
    assert [e.accident_number for e in read_manifest(world.paths.out_dir / "manifest.csv")] == [
        "TST10FA900"
    ]
    assert world.requests == []


def test_download_resumes_over_runs_and_ends_with_a_verified_corpus(
    world: World, capsys: pytest.CaptureFixture[str]
) -> None:
    assert world.download("--max-files", "20") == EXIT_AGAIN  # cap reached: run again
    first = len(world.requests)
    assert world.requests[0] == "/robots.txt" and first == 1 + 20
    assert world.download("--max-files", "20") == EXIT_OK
    out = capsys.readouterr().out
    assert "Corpus complete" in out

    entries = read_manifest(world.paths.out_dir / "manifest.csv")
    assert Counter(e.group for e in entries) == Counter(
        {group_name(g): n for g, n in TARGETS.items()}
    )
    assert sum(e.aircraft_count >= 2 for e in entries) >= 3
    sample = next(e for e in entries if e.accident_number == "TST10FA900")
    assert (sample.path, sample.selection_rank) == ("samples/TST10FA900.pdf", 0)
    assert sample.source_url == REPORT_URL.format(mkey=900)
    rejected = read_rejected(world.paths.out_dir / "rejected.csv")
    reasons = Counter(r.reason for r in rejected)
    assert reasons["download failed: HTTP 404"] >= 1 and reasons["no Probable Cause section"] >= 1
    assert "--- rejected, no Probable Cause section:" in out  # shown with its first lines
    assert "  | Aviation Investigation Final Report" in out

    before = len(world.requests)
    assert world.download() == EXIT_OK  # nothing left: no request at all, same manifest
    assert len(world.requests) == before
    assert read_manifest(world.paths.out_dir / "manifest.csv") == entries
    assert verify_main([], paths=world.paths) == EXIT_OK


def test_verify_finds_a_changed_file_and_an_unknown_pdf(
    world: World, capsys: pytest.CaptureFixture[str]
) -> None:
    world.download("--max-files", "100")
    assert verify_main([], paths=world.paths) == EXIT_OK
    entry = next(e for e in read_manifest(world.paths.out_dir / "manifest.csv") if e.selection_rank)
    (world.paths.raw_root / entry.path).write_bytes(report_pdf("X", 2020, True, False, True))
    (world.paths.downloads / "UNKNOWN.pdf").write_bytes(b"%PDF-")
    assert verify_main([], paths=world.paths) == EXIT_FAILED
    out = capsys.readouterr().out
    assert f"sha256 differs: {entry.path}" in out
    assert "not in the manifest or rejected.csv: corpus/UNKNOWN.pdf" in out


def test_a_changed_export_stops_before_any_request(world: World) -> None:
    world.paths.exports["export.csv"] = "0" * 64
    assert world.download() == EXIT_FAILED
    assert select_main([], paths=world.paths) == EXIT_FAILED
    assert world.requests == []


def test_max_requests_stops_the_run_and_403s_before_the_stop_stay_rejected(
    world: World, capsys: pytest.CaptureFixture[str]
) -> None:
    world.forbid_all = True
    assert world.download("--max-requests", "3") == EXIT_AGAIN
    assert len(world.requests) == 3  # robots.txt + 2 PDFs, then the cap
    forbidden = world.requests[1:]
    assert "Stopped: reached --max-requests 3" in capsys.readouterr().out
    rejected = read_rejected(world.paths.out_dir / "rejected.csv")
    assert [r.reason for r in rejected] == ["download failed: HTTP 403"] * 2

    world.forbid_all = False
    world.requests.clear()
    assert world.download("--max-requests", "5") == EXIT_AGAIN
    assert len(world.requests) == 5
    assert not set(forbidden) & set(world.requests)  # a 403 is never asked again
