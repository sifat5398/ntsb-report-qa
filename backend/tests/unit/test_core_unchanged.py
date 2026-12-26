"""Phase 7 (D-034): the guardrails are a wrapper. The core pipeline that Day 4 measured
stays byte for byte the same, compared with the hashes in eval/freeze_day4.json.

If this test fails, the core changed: the Day 4 numbers (D-033) no longer describe it.
Do not update the freeze file. A wanted core change needs the owner's decision, a dated
entry in DECISIONS.md and a new evaluation set.
"""

import hashlib
import json
from pathlib import Path

from app.config import Settings
from app.corpus.manifest import REPO_ROOT
from app.evaluation.core_freeze import CORE_FILES, core_problems, frozen_files, is_core
from app.evaluation.final_eval import FREEZE_PATH


def test_the_core_is_the_one_day_4_measured() -> None:
    assert core_problems(frozen_files(), REPO_ROOT) == []


def test_the_list_covers_the_measured_pipeline() -> None:
    core = {Path(p).name for p in frozen_files() if is_core(p)}
    assert {"answer.py", "prompt.py", "citations.py", "output.py", "rerank.py", "service.py",
            "vector.py", "dedup.py", "chunker.py", "cleaner.py"} <= core  # fmt: skip
    assert set(CORE_FILES) <= set(frozen_files())


def test_the_settings_that_change_answers_keep_their_defaults() -> None:
    freeze = json.loads(FREEZE_PATH.read_text(encoding="utf-8"))
    fields = Settings.model_fields
    assert fields["refusal_min_similarity"].default == freeze["retrieval"]["min_similarity"]
    assert fields["embed_input"].default == freeze["retrieval"]["embed_input"]


def test_every_kind_of_change_is_found(tmp_path: Path) -> None:
    folder = tmp_path / "backend/app/retrieval"
    folder.mkdir(parents=True)
    (folder / "same.py").write_bytes(b"a")
    (folder / "edited.py").write_bytes(b"b2")
    (folder / "added.py").write_bytes(b"c")
    frozen = {
        f"backend/app/retrieval/{name}": hashlib.sha256(data).hexdigest()
        for name, data in (("same.py", b"a"), ("edited.py", b"b"), ("gone.py", b"d"))
    } | {"backend/app/main.py": "not core"}
    assert core_problems(frozen, tmp_path) == [
        "changed: backend/app/retrieval/edited.py",
        "missing: backend/app/retrieval/gone.py",
        "new: backend/app/retrieval/added.py",
    ]
