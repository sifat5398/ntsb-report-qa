"""The core pipeline that Day 4 measured stays byte for byte the same (D-034): compared
with the hashes in eval/freeze_day4.json by a unit test and before a guard run."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

from app.evaluation.final_eval import FREEZE_PATH

# Everything that decides what is retrieved, asked, checked, cited or refused, and how
# stored text is made from a file. Not here: the API layer, config.py (checked by the unit
# test), main.py, and the ingest command, pipeline and store, which Phase 7 and 8 may extend.
CORE_DIRS = ("backend/app/retrieval", "backend/app/generation", "backend/app/embedding")
CORE_FILES = (
    "backend/app/text_utils.py",
    "backend/app/ingestion/chunker.py",
    "backend/app/ingestion/cleaner.py",
    "backend/app/ingestion/headings.py",
    "backend/app/ingestion/models.py",
    "backend/app/ingestion/parser.py",
)


def is_core(path: str) -> bool:
    return path in CORE_FILES or path.startswith(tuple(f"{d}/" for d in CORE_DIRS))


def core_problems(frozen: dict[str, str], root: Path) -> list[str]:
    """Changed, missing and new core files."""
    expected = {p: h for p, h in frozen.items() if is_core(p)}
    found = {p for p in CORE_FILES if (root / p).is_file()}
    for d in CORE_DIRS:
        found |= {str(p.relative_to(root)) for p in (root / d).rglob("*.py")}
    out = [f"missing: {p}" for p in expected if p not in found]
    out += [f"new: {p}" for p in found if p not in expected]
    out += [
        f"changed: {p}"
        for p in found & set(expected)
        if hashlib.sha256((root / p).read_bytes()).hexdigest() != expected[p]
    ]
    return sorted(out)


def frozen_files() -> dict[str, str]:
    files: dict[str, str] = json.loads(FREEZE_PATH.read_text(encoding="utf-8"))["files"]
    return files
