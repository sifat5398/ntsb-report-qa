"""Human labels for the judge check (D-030 pre-registration, item 6).

A seeded sample of 45 distinct judged claims, about half per arm, goes into a CSV
the owner fills in a spreadsheet: id, question, claim, cited_quote, source_text,
label, note. The judge's verdict is never in the file: the items are built without
it, so it cannot leak. A key file next to the CSV maps each row id (L01, L02, ...)
to the claim key(s) it stands for; a claim that both arms made with the same
sources appears once and its label counts for both.

Labels: S (supported), P (partly supported), U (not supported).
"""

from __future__ import annotations

import csv
import json
import random
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from app.evaluation.answer_metrics import claim_key
from app.text_utils import normalize_ws

COLUMNS = ("id", "question", "claim", "cited_quote", "source_text", "label", "note")
SAMPLE_SIZE = 45
SAMPLE_SEED = 20261210
VALID = ("S", "P", "U")
SEP = "\n---\n"


@dataclass
class LabelItem:
    """One claim to label. On purpose there is no field for the judge's verdict."""

    keys: list[str]  # claim keys this row stands for (two when both arms made it)
    arm: str
    qid: str
    question: str
    claim: str
    cited_quote: str
    source_text: str
    id: str = ""
    extra: dict[str, Any] = field(default_factory=dict)


def judged_claims(
    records: Sequence[Mapping[str, Any]], judge_rows: Sequence[Mapping[str, Any]]
) -> list[LabelItem]:
    """Distinct claims that have a judge verdict, in a fixed order (arm, id, claim)."""
    judged = {
        row["task_id"]
        for row in judge_rows
        if str(row["task_id"]).endswith(":faith") and "verdicts" in row
    }
    seen: dict[tuple[str, str, str], LabelItem] = {}
    out: list[LabelItem] = []
    for r in sorted(records, key=lambda x: (x["arm"], x["id"])):
        if r["refused"] or f"{r['arm']}:{r['id']}:faith" not in judged:
            continue
        cites = {c["n"]: c for c in r["citations"]}
        for i, c in enumerate(r["claims"], 1):
            used = [cites[n] for n in c["citations"] if n in cites]
            quote = " | ".join(u["quote"] for u in used)
            source = SEP.join(
                f"[{u['n']}] {u['accident_number'] or '-'} | {u['section'] or '-'}\n"
                f"{u['chunk_text']}"
                for u in used
            )
            ident = (r["id"], normalize_ws(c["text"]).lower(), source)
            key = claim_key(r["arm"], r["id"], i)
            if ident in seen:
                seen[ident].keys.append(key)
                continue
            item = LabelItem([key], r["arm"], r["id"], r["question"], c["text"], quote, source)
            seen[ident] = item
            out.append(item)
    return out


def sample(
    items: Sequence[LabelItem], n: int = SAMPLE_SIZE, seed: int = SAMPLE_SEED
) -> list[LabelItem]:
    """About half per arm (k10 gets the odd one); all items when there are n or fewer.
    The rows are shuffled with the same seed and numbered L01, L02, ..."""
    rng = random.Random(seed)
    if len(items) <= n:
        chosen = list(items)
    else:
        by_arm = {a: [x for x in items if x.arm == a] for a in ("k10", "k20")}
        want = {"k10": (n + 1) // 2, "k20": n // 2}
        short = {a: max(want[a] - len(by_arm[a]), 0) for a in want}
        want = {"k10": want["k10"] - short["k10"] + short["k20"],
                "k20": want["k20"] - short["k20"] + short["k10"]}  # fmt: skip
        chosen = [x for a in ("k10", "k20") for x in rng.sample(by_arm[a], want[a])]
    rng.shuffle(chosen)
    width = max(2, len(str(len(chosen))))
    for i, item in enumerate(chosen, 1):
        item.id = f"L{i:0{width}d}"
    return chosen


def write_sheet(
    csv_path: Path, key_path: Path, items: Sequence[LabelItem], meta: Mapping[str, Any]
) -> None:
    """The CSV (utf-8 with BOM so spreadsheets read it) and the key file. Never overwrites."""
    for p in (csv_path, key_path):
        if p.exists():
            raise FileExistsError(f"{p} exists; labels are never overwritten")
    csv_path.parent.mkdir(parents=True, exist_ok=True)
    with csv_path.open("w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f, quoting=csv.QUOTE_ALL)
        w.writerow(COLUMNS)
        for x in items:
            w.writerow([x.id, x.question, x.claim, x.cited_quote, x.source_text, "", ""])
    key = {
        "meta": {**meta, "seed": SAMPLE_SEED, "rows": len(items),
                 "per_arm": {a: sum(x.arm == a for x in items) for a in ("k10", "k20")}},
        "rows": {x.id: x.keys for x in items},
    }  # fmt: skip
    key_path.write_text(json.dumps(key, indent=1) + "\n", encoding="utf-8")


class LabelError(ValueError):
    pass


def read_sheet(csv_path: Path, key_path: Path) -> tuple[dict[str, str], list[str]]:
    """The filled CSV -> (claim key -> label, ids still blank). A label other than
    S / P / U (any case, spaces ignored) or an unknown id is an error."""
    rows = json.loads(key_path.read_text(encoding="utf-8"))["rows"]
    labels: dict[str, str] = {}
    blank: list[str] = []
    with csv_path.open(newline="", encoding="utf-8-sig") as f:
        reader = csv.DictReader(f)
        if tuple(reader.fieldnames or ()) != COLUMNS:
            raise LabelError(f"columns must be {COLUMNS}, got {reader.fieldnames}")
        for row in reader:
            rid = row["id"].strip()
            if rid not in rows:
                raise LabelError(f"unknown row id {rid!r}")
            label = row["label"].strip().upper()
            if not label:
                blank.append(rid)
                continue
            if label not in VALID:
                raise LabelError(f"{rid}: label {row['label']!r} is not S, P or U")
            for key in rows[rid]:
                labels[key] = label
    return labels, blank
