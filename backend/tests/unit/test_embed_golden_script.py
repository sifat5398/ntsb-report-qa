"""scripts/embed_golden.py question loading (no network, no cache writes)."""

import importlib.util
from pathlib import Path
from types import ModuleType

import pytest

from app.evaluation.golden import DEV_6B_PATH

SCRIPT = Path(__file__).resolve().parents[3] / "scripts" / "embed_golden.py"


def load() -> ModuleType:
    spec = importlib.util.spec_from_file_location("embed_golden_script", SCRIPT)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_the_6b_set_is_dev_only_and_never_opens_the_test_split(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    script = load()

    def refuse() -> None:
        raise AssertionError("the test split was opened")

    monkeypatch.setattr(script, "final_questions", refuse)
    questions = script.load_questions("6b")
    assert {q.split for q in questions} == {"dev"}
    assert len(questions) == sum(1 for line in DEV_6B_PATH.read_text().splitlines() if line)
    assert all(71 <= int(q.id[1:]) <= 106 for q in questions)
    with pytest.raises(AssertionError, match="test split was opened"):
        script.load_questions("golden")
