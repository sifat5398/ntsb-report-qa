"""scripts/eval_answers.py metrics step on temp files (no network, no database)."""

import importlib.util
import json
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

from app.evaluation.answer_metrics import NOT_VALIDATED

SCRIPT = Path(__file__).resolve().parents[3] / "scripts" / "eval_answers.py"


def load() -> ModuleType:
    spec = importlib.util.spec_from_file_location("eval_answers", SCRIPT)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def rec(qid: str, arm: str, answerable: bool, refused: bool, seen: bool) -> dict[str, Any]:
    return {
        "id": qid, "arm": arm, "answerable": answerable, "refused": refused, "seen": seen,
        "refusal_reason": "model_refused" if refused else None,
        "claims": [] if refused else [{"text": "c", "citations": [1]}],
        "citations_proposed": None if refused else 1, "citations_invalid": 0,
        "quote_failures": [],
    }  # fmt: skip


def write(path: Path, data: dict[str, Any]) -> Path:
    path.write_text(json.dumps(data), encoding="utf-8")
    return path


def test_metrics_step_writes_the_report_and_keeps_k_10_without_labels(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    records = [rec("G001", arm, True, False, True) for arm in ("k10", "k20")]
    records += [rec("G047", arm, False, True, False) for arm in ("k10", "k20")]
    answers = write(tmp_path / "answers_dev_x.json",
                    {"meta": {"split": "dev", "complete": True}, "records": records})  # fmt: skip
    rows = []
    for arm in ("k10", "k20"):
        rows.append({"task_id": f"{arm}:G001:faith", "verdicts": [{"claim": 1, "label": "S"}]})
        stated = [{"fact": 1, "stated": True}, {"fact": 2, "stated": True}]
        rows.append({"task_id": f"{arm}:G001:facts", "verdicts": stated})
    meta = {"answers_file": answers.name, "complete": True}
    judge = write(tmp_path / "judge_dev_x.json", {"meta": meta, "rows": rows})
    out = tmp_path / "metrics.json"
    code = load().main(["metrics", "--answers", str(answers), "--judge", str(judge),
                        "--out", str(out)])  # fmt: skip
    assert code == 0
    report = json.loads(out.read_text(encoding="utf-8"))
    assert report["k_rule"]["k"] == 10 and "no human labels" in report["k_rule"]["why"]
    assert set(report["arms"]["k10"]) == {"all", "unseen"}
    assert report["arms"]["k10"]["unseen"]["refusals"]["questions"] == 1  # G001 is seen
    printed = capsys.readouterr().out
    assert NOT_VALIDATED in printed and "k rule (D-030): k = 10" in printed


def test_metrics_step_refuses_an_incomplete_answers_file(tmp_path: Path) -> None:
    answers = write(tmp_path / "answers_dev_x.json",
                    {"meta": {"split": "dev", "complete": False}, "records": []})  # fmt: skip
    assert load().main(["metrics", "--answers", str(answers)]) == 1
