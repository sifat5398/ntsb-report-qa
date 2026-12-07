"""Reading CAROL exports: validation, de-duplication, fingerprints (D-026). Our own tiny CSVs."""

import csv
from pathlib import Path

import pytest

from app.corpus.carol import (
    COLUMNS,
    ENCODING,
    EXPECTED_HEADER_LEN,
    REPORT_URL,
    ExportError,
    file_sha256,
    load_exports,
)

HEADER = [*COLUMNS, *(f"Other{i}" for i in range(EXPECTED_HEADER_LEN - len(COLUMNS)))]


def row(number: str = "ERA12FA007", mkey: str = "82161", **values: str) -> list[str]:
    base = {
        "NtsbNo": number,
        "Mkey": mkey,
        "EventDate": "2011-10-05",
        "City": "Matinicus Island",
        "State": "ME",
        "N#": "N70437",
        "HighestInjuryLevel": "Fatal",
        "FatalInjuryCount": "1",
        "Make": "CESSNA",
        "Model": "207A",
        "AirCraftCategory": "Airplane",
    }
    base.update(values)
    return [base.get(h, "x") for h in HEADER] + [""]  # CAROL rows end with an empty field


def write(folder: Path, name: str, rows: list[list[str]], header: list[str] = HEADER) -> str:
    path = folder / name
    with path.open("w", encoding=ENCODING, newline="") as fh:  # with the byte-order mark
        writer = csv.writer(fh)
        writer.writerow(header)
        writer.writerows(rows)
    return file_sha256(path)


def test_a_valid_row_becomes_a_candidate(tmp_path: Path) -> None:
    sha = write(tmp_path, "a.csv", [row()])
    pool = load_exports(tmp_path, {"a.csv": sha})
    [c] = pool.candidates
    assert (c.accident_number, c.mkey, str(c.event_date), c.fatal) == (
        "ERA12FA007",
        82161,
        "2011-10-05",
        True,
    )
    assert c.title == "CESSNA 207A, N70437, Matinicus Island, ME"
    assert c.source_url == REPORT_URL.format(mkey=82161)
    assert c.source_url.endswith("/GenerateNewestReport/82161/pdf")
    assert not c.two_aircraft_hint
    assert (pool.files[0].rows, pool.files[0].valid) == (1, 1)


def test_two_aircraft_are_a_hint_and_get_a_paired_title(tmp_path: Path) -> None:
    two = row(Make="AKROTECH; CESSNA", Model="S-1; 172", AirCraftCategory="Airplane; Airplane")
    sha = write(tmp_path, "a.csv", [two])
    [c] = load_exports(tmp_path, {"a.csv": sha}).candidates
    assert c.two_aircraft_hint
    assert c.title.startswith("AKROTECH S-1; CESSNA 172, ")


@pytest.mark.parametrize(
    ("level", "count", "fatal"),
    [("Fatal", "1", True), ("Serious", "0", False), ("", "2", True), ("", "", False)],
)
def test_fatal_uses_the_level_then_the_count(
    tmp_path: Path, level: str, count: str, fatal: bool
) -> None:
    sha = write(tmp_path, "a.csv", [row(HighestInjuryLevel=level, FatalInjuryCount=count)])
    assert load_exports(tmp_path, {"a.csv": sha}).candidates[0].fatal is fatal


def test_bad_rows_are_counted_and_logged_not_guessed(tmp_path: Path) -> None:
    shifted = row("CEN24LA380", "195293")
    shifted.insert(8, "a value with an extra field")  # 120 fields, like the real shifted rows
    rows = [
        row(),
        shifted,
        row("WPR20FAMS1", "1"),
        row("CEN13FA001", "abc"),
        row("CEN13FA002", "2", EventDate="7/29/2023"),
    ]
    sha = write(tmp_path, "a.csv", rows)
    pool = load_exports(tmp_path, {"a.csv": sha})
    assert [c.accident_number for c in pool.candidates] == ["ERA12FA007"]
    assert dict(pool.bad_rows) == {
        "120 fields, expected 119 (shifted columns)": 1,
        "NtsbNo does not look like ERA12FA007": 1,
        "Mkey is not a number": 1,
        "EventDate is not a date": 1,
    }
    assert pool.bad_examples[0] == "a.csv CEN24LA380: 120 fields, expected 119 (shifted columns)"


def test_the_same_mkey_in_two_files_is_kept_once(tmp_path: Path) -> None:
    sha_a = write(tmp_path, "a.csv", [row("CEN17FA001", "5"), row("CEN17FA002", "6")])
    other = row("CEN17FA002", "6", Make="CESSNA AIRCRAFT")  # a used column differs
    sha_c = write(tmp_path, "c.csv", [row("CEN17FA001", "5"), other])
    pool = load_exports(tmp_path, {"a.csv": sha_a, "c.csv": sha_c})
    assert [c.accident_number for c in pool.candidates] == ["CEN17FA001", "CEN17FA002"]
    assert (pool.duplicates, pool.conflicts) == (2, 1)
    assert pool.candidates[1].export == "a.csv" and "CESSNA 207A" in pool.candidates[1].title


def test_a_changed_export_stops_the_selection(tmp_path: Path) -> None:
    write(tmp_path, "a.csv", [row()])
    with pytest.raises(ExportError, match="differs from the committed"):
        load_exports(tmp_path, {"a.csv": "0" * 64})


def test_a_missing_export_stops_the_selection(tmp_path: Path) -> None:
    with pytest.raises(ExportError, match="missing"):
        load_exports(tmp_path, {"a.csv": "0" * 64})


def test_a_different_header_is_refused_and_printed(tmp_path: Path) -> None:
    header = [h if h != "Mkey" else "MKey" for h in HEADER]
    sha = write(tmp_path, "a.csv", [row()], header=header)
    with pytest.raises(ExportError, match=r"missing \['Mkey'\].*Real header: \['NtsbNo', 'MKey'"):
        load_exports(tmp_path, {"a.csv": sha})
