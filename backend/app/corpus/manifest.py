"""The committed manifest of the corpus and its verification (D-026). No network.

data/corpus/manifest.csv   one row per selected report (the PDFs are NOT committed)
data/corpus/rejected.csv   every rejected candidate and why
Paths in the manifest are relative to data/raw/ (e.g. "corpus/ANC22FA011.pdf").
"""

from __future__ import annotations

import csv
from dataclasses import dataclass, field, fields
from pathlib import Path

from app.corpus.facts import page_count, sha256_bytes

REPO_ROOT = Path(__file__).resolve().parents[3]
RAW_ROOT = REPO_ROOT / "data" / "raw"
CORPUS_DIR = REPO_ROOT / "data" / "corpus"
MANIFEST_PATH = CORPUS_DIR / "manifest.csv"
REJECTED_PATH = CORPUS_DIR / "rejected.csv"
SELECTION_PATH = CORPUS_DIR / "selection.json"
PDF_DIRS = ("samples", "corpus")  # folders under data/raw/ that hold corpus PDFs


@dataclass(frozen=True, slots=True)
class ManifestEntry:
    accident_number: str
    title: str
    event_date: str  # ISO date
    source_url: str
    path: str  # relative to data/raw/
    sha256: str
    bytes: int
    page_count: int
    format: str  # measured era: old_caps | new_template
    fatal: bool
    aircraft_count: int
    group: str  # e.g. "new_template/fatal"
    selection_rank: int  # position in the seeded order; 0 for the 5 samples
    reason: str


@dataclass(frozen=True, slots=True)
class Rejection:
    accident_number: str
    event_date: str
    source_url: str
    group: str  # the group it was considered for
    selection_rank: int
    reason: str


def _write[T](path: Path, rows: list[T], cls: type[T]) -> None:
    names = [f.name for f in fields(cls)]  # type: ignore[arg-type]
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".csv.tmp")
    with tmp.open("w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=names, lineterminator="\n")
        writer.writeheader()
        for row in rows:
            writer.writerow({n: _cell(getattr(row, n)) for n in names})
    tmp.replace(path)  # never leave a half-written manifest


def _cell(value: object) -> str:
    return ("true" if value else "false") if isinstance(value, bool) else str(value)


def _read_rows(path: Path, cls: type) -> list[dict[str, str]]:
    if not path.exists():
        return []
    with path.open(newline="", encoding="utf-8") as fh:
        reader = csv.DictReader(fh)
        expected = [f.name for f in fields(cls)]
        if reader.fieldnames != expected:
            raise ValueError(f"{path.name}: columns {reader.fieldnames} != {expected}")
        return list(reader)


def write_manifest(path: Path, entries: list[ManifestEntry]) -> None:
    _write(path, sorted(entries, key=lambda e: e.accident_number), ManifestEntry)


def read_manifest(path: Path) -> list[ManifestEntry]:
    return [
        ManifestEntry(
            **{
                **r,
                "bytes": int(r["bytes"]),
                "page_count": int(r["page_count"]),
                "fatal": r["fatal"] == "true",
                "aircraft_count": int(r["aircraft_count"]),
                "selection_rank": int(r["selection_rank"]),
            }  # type: ignore[arg-type]
        )
        for r in _read_rows(path, ManifestEntry)
    ]


def write_rejected(path: Path, rows: list[Rejection]) -> None:
    _write(path, sorted(rows, key=lambda r: (r.selection_rank, r.accident_number)), Rejection)


def read_rejected(path: Path) -> list[Rejection]:
    return [
        Rejection(**{**r, "selection_rank": int(r["selection_rank"])})  # type: ignore[arg-type]
        for r in _read_rows(path, Rejection)
    ]


@dataclass
class VerifyReport:
    checked: int = 0
    missing: list[str] = field(default_factory=list)
    sha256_mismatch: list[str] = field(default_factory=list)
    page_count_mismatch: list[str] = field(default_factory=list)
    not_in_manifest: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not (self.missing or self.sha256_mismatch or self.page_count_mismatch)


def verify(entries: list[ManifestEntry], raw_root: Path = RAW_ROOT) -> VerifyReport:
    """Check every manifest file on disk. Extra PDFs are listed but are not an error."""
    report = VerifyReport()
    listed = {e.path for e in entries}
    for e in entries:
        report.checked += 1
        file = raw_root / e.path
        if not file.is_file():
            report.missing.append(e.path)
            continue
        data = file.read_bytes()
        if sha256_bytes(data) != e.sha256:
            report.sha256_mismatch.append(e.path)
            continue
        pages = page_count(data)
        if pages != e.page_count:
            report.page_count_mismatch.append(f"{e.path}: {pages} pages, manifest {e.page_count}")
    for folder in PDF_DIRS:
        for pdf in sorted((raw_root / folder).glob("*.pdf")):
            rel = pdf.relative_to(raw_root).as_posix()
            if rel not in listed:
                report.not_in_manifest.append(rel)
    return report
