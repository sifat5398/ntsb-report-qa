"""The human-labels sheet (D-030): seeded sample, no judge verdict in any file, and
reading the filled sheet back. No network."""

import csv
import dataclasses
import json
from pathlib import Path
from typing import Any

import pytest

from app.evaluation import labels as lb

JUDGE_REASON = "JUDGE-REASON-MUST-NOT-LEAK"


def rec(qid: str, arm: str, n_claims: int, text: str = "Claim {i} of {qid}.") -> dict[str, Any]:
    chunk = f"Chunk text of {qid}: the airplane accumulated ice during the descent."
    return {
        "id": qid, "arm": arm, "question": f"Question {qid}?", "refused": False,
        "claims": [{"text": text.format(i=i, qid=qid), "citations": [1]}
                   for i in range(1, n_claims + 1)],
        "citations": [{"n": 1, "quote": f"quote {qid}", "accident_number": "ANC21LA073",
                       "section": "Analysis", "chunk_text": chunk}],
    }  # fmt: skip


def judge_row(arm: str, qid: str, n: int, label: str = "U") -> dict[str, Any]:
    return {"task_id": f"{arm}:{qid}:faith",
            "verdicts": [{"claim": i, "label": label, "reason": JUDGE_REASON}
                         for i in range(1, n + 1)]}  # fmt: skip


def corpus(per_arm: int) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """`per_arm` questions per arm with 2 claims each; claim text differs by arm."""
    records, rows = [], []
    for arm in ("k10", "k20"):
        for i in range(per_arm):
            qid = f"G{i:03d}"
            records.append(rec(qid, arm, 2, text=f"{arm} claim {{i}} of {{qid}}."))
            rows.append(judge_row(arm, qid, 2))
    return records, rows


def test_items_have_no_field_for_the_judge_verdict() -> None:
    names = {f.name for f in dataclasses.fields(lb.LabelItem)}
    assert not names & {"label", "verdict", "judge", "judge_label", "reason"}


def test_only_judged_answered_claims_and_duplicates_across_arms_merge() -> None:
    same = [rec("G001", "k10", 1), rec("G001", "k20", 1), rec("G002", "k10", 1)]
    refused = rec("G003", "k10", 1) | {"refused": True}
    rows = [judge_row("k10", "G001", 1), judge_row("k20", "G001", 1), judge_row("k10", "G003", 1)]
    items = lb.judged_claims([*same, refused], rows)  # G002 not judged, G003 refused
    assert len(items) == 1 and items[0].keys == ["k10:G001:c1", "k20:G001:c1"]


def test_sample_is_seeded_about_half_per_arm_and_numbered() -> None:
    records, rows = corpus(30)  # 60 distinct claims per arm
    a = lb.sample(lb.judged_claims(records, rows))
    b = lb.sample(lb.judged_claims(records, rows))
    assert [x.keys for x in a] == [x.keys for x in b]
    assert len(a) == 45 and sum(x.arm == "k10" for x in a) == 23
    assert [x.id for x in a] == [f"L{i:02d}" for i in range(1, 46)]


def test_a_short_arm_is_filled_from_the_other_and_few_claims_are_all_taken() -> None:
    records, rows = corpus(30)
    k10_few = [r for r in records if r["arm"] == "k20" or r["id"] < "G005"]
    items = lb.judged_claims(k10_few, rows)  # k10: 10 claims, k20: 60
    chosen = lb.sample(items)
    assert len(chosen) == 45 and sum(x.arm == "k10" for x in chosen) == 10
    small, small_rows = corpus(5)
    assert len(lb.sample(lb.judged_claims(small, small_rows))) == 20


def test_the_sheet_holds_no_judge_verdict(tmp_path: Path) -> None:
    records, rows = corpus(30)
    chosen = lb.sample(lb.judged_claims(records, rows))
    sheet, key = tmp_path / "dev_claims.csv", tmp_path / "dev_claims.key.json"
    lb.write_sheet(sheet, key, chosen, {"answers_file": "a.json"})
    raw = sheet.read_text(encoding="utf-8-sig")
    with sheet.open(newline="", encoding="utf-8-sig") as f:
        table = list(csv.DictReader(f))
    assert tuple(table[0].keys()) == lb.COLUMNS
    assert not {"verdict", "judge", "judge_label", "reason"} & set(table[0])
    assert all(row["label"] == "" and row["note"] == "" for row in table)
    assert JUDGE_REASON not in raw and JUDGE_REASON not in key.read_text(encoding="utf-8")
    assert '"label"' in raw.splitlines()[0] and len(table) == 45
    assert table[0]["source_text"].startswith("[1] ANC21LA073 | Analysis\n")
    with pytest.raises(FileExistsError):
        lb.write_sheet(sheet, key, chosen, {})


def fill(sheet: Path, labels: dict[str, str]) -> None:
    with sheet.open(newline="", encoding="utf-8-sig") as f:
        table = list(csv.DictReader(f))
    for row in table:
        row["label"] = labels.get(row["id"], "")
    with sheet.open("w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=lb.COLUMNS)
        w.writeheader()
        w.writerows(table)


def test_reading_the_filled_sheet(tmp_path: Path) -> None:
    same = [rec("G001", "k10", 1), rec("G001", "k20", 1), rec("G002", "k10", 1)]
    rows = [judge_row("k10", "G001", 1), judge_row("k20", "G001", 1), judge_row("k10", "G002", 1)]
    chosen = lb.sample(lb.judged_claims(same, rows))
    sheet, key = tmp_path / "s.csv", tmp_path / "s.key.json"
    lb.write_sheet(sheet, key, chosen, {})
    by_qid = {x.qid: x.id for x in chosen}
    fill(sheet, {by_qid["G001"]: " s "})  # G002 left blank
    labels, blank = lb.read_sheet(sheet, key)
    assert labels == {"k10:G001:c1": "S", "k20:G001:c1": "S"}  # one row counts for both arms
    assert blank == [by_qid["G002"]]
    fill(sheet, {by_qid["G001"]: "yes"})
    with pytest.raises(lb.LabelError, match="not S, P or U"):
        lb.read_sheet(sheet, key)
    data = json.loads(key.read_text(encoding="utf-8"))
    data["rows"].pop(by_qid["G001"])
    key.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(lb.LabelError, match="unknown row id"):
        lb.read_sheet(sheet, key)
