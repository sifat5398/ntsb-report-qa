"""Read the owner's CAROL exports (D-026). No network.

The exports are "Download Summary (CSV)" files from https://data.ntsb.gov/carol-main-public
(aviation, USA, report status Completed), saved in data/raw/carol/ and never
committed. Only their names, sha256 values and the seed are committed
(data/corpus/selection.json), so the same files always give the same corpus.

Every row is validated. A bad row is counted and logged, never guessed:
- about 10 rows per file have 120 or 121 fields instead of 119 (118 columns
  plus a trailing empty field). Their first columns are right, but later
  columns are shifted (ReportUrl holds "Approved by Office Director"), so the
  whole row is rejected;
- NtsbNo must look like ERA12FA007, Mkey must be a number, EventDate must be a date.
"""

from __future__ import annotations

import csv
import hashlib
import re
from collections import Counter
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

ENCODING = "utf-8-sig"  # the files start with a byte-order mark
# File name -> sha256, from the owner's Mac (2026-12-07). A changed file stops the selection.
EXPORTS: dict[str, str] = {
    "carol_export_A_newest_10000.csv": (
        "b2b819a451f229aeb33f9659c88fdcb9c66eebec6566f8f3193ca264b9ba08f3"
    ),
    "carol_export_B_2008-2012.csv": (
        "1abbc9ee459c18b7236c40cce13f09bd59e7eba7dc4d0461a9341a100d6fdd9d"
    ),
    "carol_export_C_2013-2017.csv": (
        "f65438f89f05fcda4b3ea89c51dfa7d66bf8860e7a054e91bd8c54ea00eb39d2"
    ),
}
COLUMNS = (
    "NtsbNo",
    "Mkey",
    "EventDate",
    "City",
    "State",
    "N#",
    "HighestInjuryLevel",
    "FatalInjuryCount",
    "Make",
    "Model",
    "AirCraftCategory",
)
EXPECTED_HEADER_LEN = 118
REPORT_URL = (
    "https://data.ntsb.gov/carol-repgen/api/Aviation/ReportMain/GenerateNewestReport/{mkey}/pdf"
)
NTSB_NO = re.compile(r"^[A-Z]{3}\d{2}[A-Z]{2}\d{3}[A-Z]?$")


class ExportError(RuntimeError):
    """The exports are missing, changed or not in the expected format: stop, never guess."""


@dataclass(frozen=True, slots=True)
class Candidate:
    accident_number: str
    mkey: int
    event_date: date
    fatal: bool
    title: str
    source_url: str
    two_aircraft_hint: bool  # the export lists 2+ aircraft; only the PDF decides (D-026)
    export: str

    @property
    def year(self) -> int:
        return self.event_date.year


@dataclass
class ExportFile:
    name: str
    sha256: str
    rows: int = 0
    valid: int = 0


@dataclass
class Pool:
    candidates: list[Candidate]
    files: list[ExportFile]
    bad_rows: Counter[str] = field(default_factory=Counter)  # reason -> count
    bad_examples: list[str] = field(default_factory=list)  # first few, for the log
    duplicates: int = 0  # same Mkey in two files (A and C overlap 2017-07..09)
    conflicts: int = 0  # duplicates whose used columns differ (expected 0)


def file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for block in iter(lambda: fh.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def make_title(row: dict[str, str]) -> str:
    """'CESSNA 207A, N70437, Matinicus Island, ME'; two aircraft are joined with '; '."""
    makes, models = row["Make"].split("; "), row["Model"].split("; ")
    if len(makes) == len(models):
        aircraft = "; ".join(f"{a} {b}".strip() for a, b in zip(makes, models, strict=True))
    else:
        aircraft = f"{row['Make']} {row['Model']}".strip()
    parts = [aircraft, row["N#"], row["City"], row["State"]]
    return ", ".join(p.strip() for p in parts if p.strip())


def is_fatal(row: dict[str, str]) -> bool:
    level = row["HighestInjuryLevel"].strip()
    if level:
        return level == "Fatal"
    count = row["FatalInjuryCount"].strip()  # 40 rows have no level; fall back to the count
    return count.isdigit() and int(count) > 0


def check_row(raw: list[str], header: list[str]) -> tuple[dict[str, str] | None, str]:
    """Return (row, "") or (None, reason)."""
    if len(raw) != len(header) + 1 or raw[-1].strip():
        return None, f"{len(raw)} fields, expected {len(header) + 1} (shifted columns)"
    row = dict(zip(header, raw[:-1], strict=True))
    if not NTSB_NO.match(row["NtsbNo"]):
        return None, "NtsbNo does not look like ERA12FA007"
    if not row["Mkey"].isdigit():
        return None, "Mkey is not a number"
    try:
        date.fromisoformat(row["EventDate"])
    except ValueError:
        return None, "EventDate is not a date"
    return row, ""


def read_header(path: Path) -> list[str]:
    with path.open(encoding=ENCODING, newline="") as fh:
        header = next(csv.reader(fh), [])
    missing = [c for c in COLUMNS if c not in header]
    if missing or len(header) != EXPECTED_HEADER_LEN:
        raise ExportError(
            f"{path.name}: unexpected header ({len(header)} columns, missing {missing}). "
            f"Real header: {header}"
        )
    return header


def load_exports(folder: Path, expected: dict[str, str] = EXPORTS) -> Pool:
    files: list[ExportFile] = []
    for name, sha in expected.items():
        path = folder / name
        if not path.is_file():
            raise ExportError(
                f"{path} is missing. This command only chose the reports, and you"
                " do not need it to run the app: use `make load-reports` (D-037)."
            )
        actual = file_sha256(path)
        if actual != sha:
            raise ExportError(
                f"{name}: sha256 {actual} differs from the committed {sha}. "
                "A different export gives a different corpus; stop."
            )
        files.append(ExportFile(name, actual))

    pool = Pool(candidates=[], files=files)
    by_mkey: dict[int, tuple[Candidate, tuple[str, ...]]] = {}
    for info in files:
        path = folder / info.name
        header = read_header(path)
        with path.open(encoding=ENCODING, newline="") as fh:
            reader = csv.reader(fh)
            next(reader)
            for raw in reader:
                info.rows += 1
                row, reason = check_row(raw, header)
                if row is None:
                    pool.bad_rows[reason] += 1
                    if len(pool.bad_examples) < 5:
                        number = raw[0] if raw else "?"
                        pool.bad_examples.append(f"{info.name} {number}: {reason}")
                    continue
                info.valid += 1
                used = tuple(row[c] for c in COLUMNS)
                cand = Candidate(
                    accident_number=row["NtsbNo"],
                    mkey=int(row["Mkey"]),
                    event_date=date.fromisoformat(row["EventDate"]),
                    fatal=is_fatal(row),
                    title=make_title(row),
                    source_url=REPORT_URL.format(mkey=int(row["Mkey"])),
                    two_aircraft_hint=";" in row["AirCraftCategory"],
                    export=info.name,
                )
                if cand.mkey in by_mkey:
                    pool.duplicates += 1
                    pool.conflicts += by_mkey[cand.mkey][1] != used
                    continue  # keep the first copy (files in order A, B, C)
                by_mkey[cand.mkey] = (cand, used)
    pool.candidates = sorted((c for c, _ in by_mkey.values()), key=lambda c: c.accident_number)
    numbers = Counter(c.accident_number for c in pool.candidates)
    if clash := [n for n, k in numbers.items() if k > 1]:
        raise ExportError(f"Accident numbers with more than one Mkey: {clash[:5]}")
    return pool
