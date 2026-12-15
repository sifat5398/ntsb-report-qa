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


def test_labels_step_then_metrics_with_the_filled_sheet(tmp_path: Path) -> None:
    import csv

    records = []
    for arm in ("k10", "k20"):
        for qid in ("G001", "G002"):
            r = rec(qid, arm, True, False, qid == "G001")
            r |= {
                "question": f"{qid}?",
                "claims": [{"text": f"{arm} claim {qid}", "citations": [1]}],
                "citations": [{"n": 1, "quote": "q", "accident_number": "X", "section": "A",
                               "chunk_text": "t"}],
            }  # fmt: skip
            records.append(r)
    answers = write(tmp_path / "answers_dev_x.json",
                    {"meta": {"split": "dev", "complete": True}, "records": records})  # fmt: skip
    rows = [{"task_id": f"{arm}:{qid}:faith", "verdicts": [{"claim": 1, "label": lab,
             "reason": "JUDGE-SAYS"}]}
            for arm in ("k10", "k20") for qid, lab in (("G001", "S"), ("G002", "U"))]  # fmt: skip
    meta = {"answers_file": answers.name, "complete": True}
    judge = write(tmp_path / "judge_dev_x.json", {"meta": meta, "rows": rows})
    sheet = tmp_path / "dev_claims_x.csv"
    script = load()
    common = ["--answers", str(answers), "--judge", str(judge)]
    assert script.main(["labels", *common, "--out", str(sheet)]) == 0
    text = sheet.read_text(encoding="utf-8-sig")
    assert "JUDGE-SAYS" not in text
    with sheet.open(newline="", encoding="utf-8-sig") as f:
        table = list(csv.DictReader(f))
    assert len(table) == 4
    for row in table:  # the human agrees with the judge on every claim
        row["label"] = "S" if "G001" in row["claim"] else "U"
    with sheet.open("w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=list(table[0]))
        w.writeheader()
        w.writerows(table)
    out = tmp_path / "m.json"
    assert script.main(["metrics", *common, "--labels", str(sheet), "--out", str(out)]) == 0
    v = json.loads(out.read_text(encoding="utf-8"))["validation"]
    assert v["n"] == 4 and v["agreement"] == 1.0 and v["kappa"] == 1.0


def test_metrics_key_option_reads_a_renamed_filled_sheet(tmp_path: Path) -> None:
    import csv

    records = []
    for arm in ("k10", "k20"):
        r = rec("G001", arm, True, False, True)
        r |= {
            "question": "G001?",
            "claims": [{"text": f"{arm} claim", "citations": [1]}],
            "citations": [{"n": 1, "quote": "q", "accident_number": "X", "section": "A",
                           "chunk_text": "t"}],
        }  # fmt: skip
        records.append(r)
    answers = write(tmp_path / "answers_dev_x.json",
                    {"meta": {"split": "dev", "complete": True}, "records": records})  # fmt: skip
    rows = [{"task_id": f"{arm}:G001:faith", "verdicts": [{"claim": 1, "label": "S"}]}
            for arm in ("k10", "k20")]  # fmt: skip
    meta = {"answers_file": answers.name, "complete": True}
    judge = write(tmp_path / "judge_dev_x.json", {"meta": meta, "rows": rows})
    sheet = tmp_path / "dev_claims_x.csv"
    script = load()
    common = ["--answers", str(answers), "--judge", str(judge)]
    assert script.main(["labels", *common, "--out", str(sheet)]) == 0
    with sheet.open(newline="", encoding="utf-8-sig") as f:
        table = list(csv.DictReader(f))
    for row in table:
        row["label"] = "S"
    renamed = tmp_path / "dev_claims_x.labeled_by_someone.csv"  # no BOM, another name
    with renamed.open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=list(table[0]))
        w.writeheader()
        w.writerows(table)
    key = sheet.with_suffix(".key.json")
    out = tmp_path / "m.json"
    labels = ["--labels", str(renamed)]
    with pytest.raises(FileNotFoundError):  # the default key name does not exist
        script.main(["metrics", *common, *labels, "--out", str(out)])
    assert not out.exists()
    assert script.main(["metrics", *common, *labels, "--key", str(key), "--out", str(out)]) == 0
    v = json.loads(out.read_text(encoding="utf-8"))["validation"]
    assert v["n"] == len(table) and v["agreement"] == 1.0
    assert script.main(["metrics", *common, "--key", str(key), "--out", str(out)]) == 1


def test_metrics_set_6b_reports_deterministic_metrics_only(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    from app.evaluation.golden import DEV_6B_PATH, read_jsonl

    qs = {q.id: q for q in read_jsonl(DEV_6B_PATH)}
    records = []
    for qid in ("G071", "G092", "G103"):
        q = qs[qid]
        r = rec(qid, "k10", q.answerable, not q.answerable, False)
        quote = q.evidence[0].quote if q.evidence else ""
        r |= {"citations": [{"chunk_text": quote}] if q.answerable else [],
              "retrieval_finds": True if q.answerable else None}  # fmt: skip
        records.append(r)
    meta = {"split": "dev", "set": "6b", "complete": True}
    answers = write(tmp_path / "answers_dev6b_x.json", {"meta": meta, "records": records})
    out = tmp_path / "m6b.json"
    script = load()
    assert script.main(["metrics", "--set", "6b", "--answers", str(answers),
                        "--out", str(out)]) == 0  # fmt: skip
    k10 = json.loads(out.read_text(encoding="utf-8"))["arms"]["k10"]
    assert k10["new36"]["cites_gold"]["cites_gold"] == 2
    assert k10["new32"]["cites_gold"]["ids"] == ["G071"]
    assert k10["header4"]["cites_gold"]["ids"] == ["G092"]
    printed = capsys.readouterr().out
    assert "no judge" in printed and "header4" in printed and "faithfulness" not in printed
    old = write(tmp_path / "answers_dev_x.json", {"meta": {"split": "dev", "complete": True},
                                                  "records": records})  # fmt: skip
    assert script.main(["metrics", "--set", "6b", "--answers", str(old)]) == 1
    assert script.main(["metrics", "--set", "6b", "--answers", str(answers),
                        "--judge", str(old)]) == 1  # fmt: skip


def test_metrics_set_old35_fills_finds_from_chunk_texts_with_no_calls(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    from app.evaluation.retrieval_eval import Hit, load_dev_questions

    questions = load_dev_questions()
    records, hits = [], {}
    for q in questions:
        for arm in ("k10", "k20"):
            r = rec(q.id, arm, q.answerable, not q.answerable, q.seen)
            cid = f"{arm}-{q.id}"
            text = q.evidence[0].quote if q.evidence else "unrelated"
            report = q.evidence[0].report if q.evidence else None
            hits[cid] = Hit(cid, report, 0, text, 0.0, None)
            r |= {"chunks": [cid], "citations": [{"chunk_text": text}] if q.answerable else []}
            records.append(r)
    meta = {"split": "dev", "complete": True}
    answers = write(tmp_path / "answers_dev_x.json", {"meta": meta, "records": records})
    asked: list[list[str]] = []

    def lookup(ids: list[str]) -> dict[str, Hit]:
        asked.append(ids)
        return hits

    script = load()
    out = tmp_path / "old35.json"
    args = script.argparse.Namespace(answers=answers, out=out, judge=None, labels=None, key=None)
    assert script.cmd_metrics_old35(args, lookup) == 0
    assert all(c.startswith("k10-") for c in asked[0])  # only the k10 arm
    report = json.loads(out.read_text(encoding="utf-8"))
    old35 = report["arms"]["k10"]["old35"]
    n_answerable = sum(q.answerable for q in questions)
    assert (
        old35["cites_gold"]["answerable"] == n_answerable == old35["retrieval_finds"]["answerable"]
    )
    assert (
        report["meta"]["set"] == "old35" and "database" in report["meta"]["retrieval_finds_source"]
    )
    assert "no judge, 0 model calls" in capsys.readouterr().out
    assert script.cmd_metrics_old35(args, lambda ids: {}) == 1  # missing chunk ids
    six = write(tmp_path / "answers_dev6b_x.json",
                {"meta": meta | {"set": "6b"}, "records": records})  # fmt: skip
    args6 = script.argparse.Namespace(answers=six, out=out, judge=None, labels=None, key=None)
    assert script.cmd_metrics_old35(args6, lookup) == 1
    assert script.main(["metrics", "--set", "old35", "--answers", str(answers),
                        "--judge", str(answers)]) == 1  # fmt: skip


def test_metrics_set_rerank_applies_the_c2_keep_rule(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    from app.evaluation.golden import DEV_6B_PATH, tuning_questions
    from app.evaluation.retrieval_eval import load_dev_questions

    def rows(questions: list[Any], arm: str) -> list[dict[str, Any]]:
        out = []
        for q in questions:
            r = rec(q.id, arm, q.answerable, not q.answerable, False)
            text = q.evidence[0].quote if q.evidence else ""
            out.append(
                r
                | {
                    "citations": [{"chunk_text": text}] if q.answerable else [],
                    "retrieval_finds": True if q.answerable else None,
                    "chunks": [],
                }
            )
        return out  # fmt: skip

    old_q, new_q = load_dev_questions(), tuning_questions(DEV_6B_PATH)
    old = write(tmp_path / "old.json", {"meta": {"complete": True}, "records": rows(old_q, "k10")})
    new = write(tmp_path / "new.json", {"meta": {"complete": True}, "records": rows(new_q, "k10")})
    cand = [r | {"set": "old35", "arm": "rerank"} for r in rows(old_q, "k10")]
    cand += [r | {"set": "new36", "arm": "rerank"} for r in rows(new_q, "k10")]
    answers = write(tmp_path / "answers_rerank_dev_x.json",
                    {"meta": {"set": "rerank", "complete": True}, "records": cand})  # fmt: skip
    out = tmp_path / "keep.json"
    args = ["metrics", "--set", "rerank", "--answers", str(answers), "--out", str(out),
            "--baseline-old35", str(old), "--baseline-new36", str(new)]  # fmt: skip
    assert load().main(args) == 0
    report = json.loads(out.read_text(encoding="utf-8"))
    assert report["kept"] is False and report["scopes"]["old35"]["cites_gold"]["net"] == 0
    assert "NOT KEPT: old35 cites gold evidence +0" in capsys.readouterr().out
    wrong = write(tmp_path / "w.json", {"meta": {"set": "6b", "complete": True}, "records": cand})
    assert load().main(["metrics", "--set", "rerank", "--answers", str(wrong)]) == 1
    assert load().main([*args, "--judge", str(old)]) == 1
