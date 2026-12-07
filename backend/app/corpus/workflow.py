"""The three corpus commands (D-026). Thin wrappers live in scripts/.

    select_reports.py   no network: check the exports, print the plan, write the outputs
    download_reports.py polite downloads (at most 20 new files per run), then re-select
    verify_corpus.py    no network: every manifest file exists with its sha256 and pages

Outputs (committed): data/corpus/manifest.csv, rejected.csv, selection.json.
Inputs (never committed): data/raw/carol/*.csv, data/raw/samples/*.pdf, data/raw/corpus/*.pdf.
Exit codes: 0 = done / OK; 1 = error or verification failed; 2 = not finished, run again.
"""

from __future__ import annotations

import argparse
import json
import time
from collections import Counter
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path

import httpx

from app.corpus.carol import EXPORTS, ExportError, Pool, load_exports
from app.corpus.download import (
    MAX_FILES_PER_RUN,
    Downloader,
    make_client,
    pdf_path,
)
from app.corpus.facts import PREVIEW_LINES, PdfFacts, inspect_pdf
from app.corpus.manifest import (
    CORPUS_DIR,
    RAW_ROOT,
    ManifestEntry,
    Rejection,
    read_manifest,
    read_rejected,
    verify,
    write_manifest,
    write_rejected,
)
from app.corpus.selection import (
    FIRST_YEAR,
    LAST_YEAR,
    SEED,
    TARGETS,
    Plan,
    Sample,
    group_name,
    pool_counts,
    select,
)
from app.ingestion.parser import ParseError

EXIT_OK, EXIT_FAILED, EXIT_AGAIN = 0, 1, 2
NO_PROBABLE_CAUSE = "no Probable Cause section"
SHOW_NO_PROBABLE_CAUSE = 3


@dataclass(frozen=True)
class Paths:
    raw_root: Path = RAW_ROOT
    out_dir: Path = CORPUS_DIR
    exports: dict[str, str] = field(default_factory=lambda: dict(EXPORTS))

    @property
    def carol(self) -> Path:
        return self.raw_root / "carol"

    @property
    def samples(self) -> Path:
        return self.raw_root / "samples"

    @property
    def downloads(self) -> Path:
        return self.raw_root / "corpus"


@dataclass
class State:
    pool: Pool
    samples: list[Sample]
    known: dict[str, PdfFacts | str]
    meta: dict[str, tuple[str, str]]  # sample accident number -> (title, source url)


def load_samples(folder: Path, pool: Pool) -> tuple[list[Sample], dict[str, tuple[str, str]]]:
    """The samples keep the accident number of their file name (that is what was embedded)."""
    by_number = {c.accident_number: c for c in pool.candidates}
    samples, meta = [], {}
    for pdf in sorted(folder.glob("*.pdf")):
        number, facts = pdf.stem, inspect_pdf(pdf.read_bytes())
        header, cand = facts.header, by_number.get(pdf.stem)
        if header is not None and header.accident_number != number:
            raise ExportError(f"{pdf.name}: page 1 says {header.accident_number}")
        if cand is not None:
            samples.append(Sample(number, cand.event_date, cand.fatal, facts))
            meta[number] = (cand.title, cand.source_url)
        elif header is not None:  # not in the exports: use page 1 (no source URL known)
            samples.append(Sample(number, header.event_date, header.fatal, facts))
            meta[number] = (header.title, "")
        else:
            raise ExportError(f"{pdf.name}: not in the exports and page 1 has no header")
    return samples, meta


def inspect_file(path: Path) -> PdfFacts | str:
    try:
        return inspect_pdf(path.read_bytes())
    except ParseError as exc:
        return f"no usable text: {exc}"


def load_known(paths: Paths) -> dict[str, PdfFacts | str]:
    """Facts of every downloaded PDF, plus earlier download failures (delete a row to retry)."""
    known: dict[str, PdfFacts | str] = {}
    rejected_csv = paths.out_dir / "rejected.csv"
    for r in read_rejected(rejected_csv):
        if r.reason.startswith("download failed"):
            known[r.accident_number] = r.reason
    for pdf in sorted(paths.downloads.glob("*.pdf")):
        known[pdf.stem] = inspect_file(pdf)
    return known


def load_state(paths: Paths) -> State:
    pool = load_exports(paths.carol, paths.exports)
    samples, meta = load_samples(paths.samples, pool)
    return State(pool, samples, load_known(paths), meta)


def plan_of(state: State) -> Plan:
    return select(state.pool.candidates, state.samples, state.known)


def manifest_rows(plan: Plan, state: State) -> list[ManifestEntry]:
    rows = []
    for p in plan.accepted:
        facts = p.facts
        assert facts is not None  # accepted picks always have facts
        if p.candidate is None or p.rank == 0:
            folder = "samples"
            title, url = state.meta[p.accident_number]
        else:
            folder = "corpus"
            title, url = p.candidate.title, p.candidate.source_url
        rows.append(
            ManifestEntry(
                accident_number=p.accident_number,
                title=title,
                event_date=p.event_date.isoformat(),
                source_url=url,
                path=f"{folder}/{p.accident_number}.pdf",
                sha256=facts.sha256,
                bytes=facts.bytes,
                page_count=facts.page_count,
                format=facts.era,
                fatal=p.group[1],
                aircraft_count=facts.aircraft_count,
                group=group_name(p.group),
                selection_rank=p.rank,
                reason=p.reason,
            )
        )
    return rows


def rejection_rows(plan: Plan) -> list[Rejection]:
    return [
        Rejection(
            r.candidate.accident_number,
            r.candidate.event_date.isoformat(),
            r.candidate.source_url,
            group_name(r.group),
            r.rank,
            r.reason,
        )
        for r in plan.rejected
    ]


def selection_summary(plan: Plan, state: State) -> dict[str, object]:
    pool = state.pool
    return {
        "seed": SEED,
        "years": [FIRST_YEAR, LAST_YEAR],
        "targets": {group_name(g): n for g, n in TARGETS.items()},
        "exports": [
            {"name": f.name, "sha256": f.sha256, "rows": f.rows, "valid_rows": f.valid}
            for f in pool.files
        ],
        "bad_rows": dict(sorted(pool.bad_rows.items())),
        "duplicate_mkeys": pool.duplicates,
        "duplicate_conflicts": pool.conflicts,
        "unique_reports": len(pool.candidates),
        "pool_by_guessed_group": pool_counts(pool.candidates),
        "status": {
            "accepted": len(plan.accepted),
            "still_to_download": len(plan.pending),
            "rejected": len(plan.rejected),
            "complete": plan.done,
        },
        "notes": plan.notes,
    }


def write_outputs(plan: Plan, state: State, paths: Paths) -> None:
    write_manifest(paths.out_dir / "manifest.csv", manifest_rows(plan, state))
    write_rejected(paths.out_dir / "rejected.csv", rejection_rows(plan))
    summary = json.dumps(selection_summary(plan, state), indent=2, sort_keys=False)
    (paths.out_dir / "selection.json").write_text(summary + "\n", encoding="utf-8")


def describe(plan: Plan, state: State, out: Callable[[str], None] = print) -> None:
    pool = state.pool
    out(
        f"Exports: {sum(f.rows for f in pool.files):,} rows; bad rows {sum(pool.bad_rows.values())}"
    )
    for reason, n in sorted(pool.bad_rows.items()):
        out(f"  {n:>4}  {reason}")
    out(f"Duplicates by Mkey: {pool.duplicates} ({pool.conflicts} differ in a used column)")
    out(f"Unique reports: {len(pool.candidates):,}; pool {FIRST_YEAR}-{LAST_YEAR} by guessed era:")
    for name, n in pool_counts(pool.candidates).items():
        out(f"  {name:<24} {n:>6,}")
    accepted = Counter(group_name(p.group) for p in plan.accepted)
    pending = Counter(group_name(p.group) for p in plan.pending)
    out("\nGroup                     target  accepted  to download")
    for g, target in TARGETS.items():
        name = group_name(g)
        out(f"  {name:<24} {target:>6} {accepted[name]:>9} {pending[name]:>12}")
    out(f"Rejected so far: {len(plan.rejected)}")
    for note in plan.notes:
        out(f"NOTE: {note}")
    show_no_probable_cause(plan, state, out)
    if plan.pending:
        out(f"\n{len(plan.pending)} PDF(s) still to download, e.g.:")
        for p in plan.pending[:5]:
            assert p.candidate is not None
            out(f"  rank {p.rank}: {p.accident_number} ({p.candidate.source_url})")
    else:
        out("\nCorpus complete: every slot is filled by a checked PDF.")


def show_no_probable_cause(plan: Plan, state: State, out: Callable[[str], None]) -> None:
    shown = [r for r in plan.rejected if r.reason == NO_PROBABLE_CAUSE][:SHOW_NO_PROBABLE_CAUSE]
    for r in shown:
        facts = state.known.get(r.candidate.accident_number)
        out(
            f"\n--- rejected, {NO_PROBABLE_CAUSE}: {r.candidate.accident_number} "
            f"(first {PREVIEW_LINES} lines) ---"
        )
        if isinstance(facts, PdfFacts):
            for line in facts.first_lines:
                out(f"  | {line}")


def parse(argv: Sequence[str] | None, prog: str, downloads: bool = False) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog=prog)
    if downloads:
        parser.add_argument("--max-files", type=int, default=MAX_FILES_PER_RUN)
        parser.add_argument(
            "--max-requests",
            type=int,
            default=None,
            help="stop after N HTTP requests (robots.txt, retries and failures all count)",
        )
    return parser.parse_args(argv)


def select_main(argv: Sequence[str] | None = None, *, paths: Paths | None = None) -> int:
    """No network. Writes the outputs for the PDFs already on disk."""
    parse(argv, "select_reports")
    paths = paths or Paths()
    try:
        state = load_state(paths)
    except ExportError as exc:
        print(f"Stopped: {exc}")
        return EXIT_FAILED
    plan = plan_of(state)
    write_outputs(plan, state, paths)
    describe(plan, state)
    return EXIT_OK


def download_main(
    argv: Sequence[str] | None = None,
    *,
    paths: Paths | None = None,
    client: httpx.Client | None = None,
    sleep: Callable[[float], None] | None = None,
) -> int:
    args = parse(argv, "download_reports", downloads=True)
    paths = paths or Paths()
    try:
        state = load_state(paths)
    except ExportError as exc:
        print(f"Stopped: {exc}")
        return EXIT_FAILED
    own_client = client is None
    client = client or make_client()
    downloader = Downloader(client, sleep=sleep or time.sleep, max_requests=args.max_requests)
    left, code = args.max_files, EXIT_OK
    try:
        while True:
            plan = plan_of(state)
            if plan.done:
                break
            if left <= 0:
                print(f"\nReached --max-files {args.max_files}. Run again to continue.")
                code = EXIT_AGAIN
                break
            result = downloader.download(plan.to_download, paths.downloads, left)
            left -= len(result.saved) + len(result.failed)
            for number in result.saved:
                state.known[number] = inspect_file(pdf_path(paths.downloads, number))
            state.known.update(result.failed)  # recorded even when the run stops right after
            if result.stopped:
                print(f"\nStopped: {result.stopped}")
                code = EXIT_AGAIN
                break
    finally:
        if own_client:
            client.close()
    plan = plan_of(state)
    write_outputs(plan, state, paths)
    print(f"\nHTTP requests this run: {downloader.requests}")
    describe(plan, state)
    return code


def verify_main(argv: Sequence[str] | None = None, *, paths: Paths | None = None) -> int:
    parse(argv, "verify_corpus")
    paths = paths or Paths()
    entries = read_manifest(paths.out_dir / "manifest.csv")
    if not entries:
        print("No manifest yet: run select_reports.py / download_reports.py first.")
        return EXIT_FAILED
    report = verify(entries, paths.raw_root)
    rejected = {
        f"corpus/{r.accident_number}.pdf" for r in read_rejected(paths.out_dir / "rejected.csv")
    }
    unknown = [p for p in report.not_in_manifest if p not in rejected]
    kept = [p for p in report.not_in_manifest if p in rejected]
    print(f"Checked {report.checked} files from the manifest.")
    for label, items in (
        ("missing", report.missing),
        ("sha256 differs", report.sha256_mismatch),
        ("page count differs", report.page_count_mismatch),
        ("not in the manifest or rejected.csv", unknown),
    ):
        for item in items:
            print(f"  {label}: {item}")
    print(f"Rejected PDFs kept on disk for review: {len(kept)}")
    if report.ok and not unknown:
        print("OK: every file matches the manifest.")
        return EXIT_OK
    print("FAILED: see the lines above.")
    return EXIT_FAILED
