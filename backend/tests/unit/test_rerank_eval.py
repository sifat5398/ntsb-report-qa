"""(c2) stage 1 metrics and gate A (D-030b) on hand-made records: no network, no DB."""

import importlib.util
import json
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

from app.evaluation.rerank_eval import compute, gate_a, in_scope, scope_metrics, scores

SCRIPT = Path(__file__).resolve().parents[3] / "scripts" / "eval_rerank.py"


def rec(qid: str, set_: str, base: bool | None, new: bool | None, **kw: Any) -> dict[str, Any]:
    def s(f: bool | None) -> dict[str, Any]:
        return {"finds": f, "recall@10": None if f is None else float(f)}

    return {"id": qid, "set": set_, "answerable": base is not None, "baseline": s(base),
            "reranked": s(new), "fallback": None, "unknown_labels": 0, "repeated_labels": 0,
            "extra_labels": 0, "cached": False, "latency_ms": 900.0, "tokens_in": 10000,
            "tokens_out": 40, "pool_size": 50, "pool_prefix_is_baseline": True} | kw  # fmt: skip


def test_paired_counts_show_gained_lost_and_net() -> None:
    rs = [rec("G001", "old35", False, True), rec("G002", "old35", True, False),
          rec("G003", "old35", False, True), rec("G047", "old35", None, None,
                                                 fallback="bad_output")]  # fmt: skip
    m = scope_metrics(rs)
    assert m["finds"] == {"baseline": 1, "reranked": 2, "gained": ["G001", "G003"],
                          "lost": ["G002"], "net": 1}  # fmt: skip
    assert m["answerable"] == 3 and m["fallbacks"] == {"bad_output": 1}
    assert m["recall@10_changed"] == {"up": ["G001", "G003"], "down": ["G002"]}


def test_header_ids_are_set_apart_from_new32() -> None:
    rs = [rec("G071", "new36", True, True), rec("G092", "new36", True, False)]
    assert [r["id"] for r in in_scope(rs, "new32")] == ["G071"]
    assert [r["id"] for r in in_scope(rs, "header4")] == ["G092"]
    assert in_scope(rs, "old35") == []


def scope(net: int) -> dict[str, Any]:
    return {"finds": {"net": net}}


def test_gate_a_needs_two_on_old35_and_no_loss_elsewhere() -> None:
    assert gate_a({"old35": scope(2), "new32": scope(0), "header4": scope(0)})["passed"]
    one = gate_a({"old35": scope(1), "new32": scope(1), "header4": scope(0)})
    assert not one["passed"] and "old35" in one["reasons"][0]
    loss = gate_a({"old35": scope(3), "new32": scope(-1), "header4": scope(0)})
    assert not loss["passed"] and "new32" in loss["reasons"][0]
    h = gate_a({"old35": scope(3), "new32": scope(0), "header4": scope(-1)})
    assert not h["passed"] and "header4" in h["reasons"][0]


def test_scores_follow_the_d030_rule() -> None:
    from gen_fixtures import make_chunk

    from app.evaluation.golden import Evidence, GoldenQuestion

    quote = "The engine lost total power during the initial climb after takeoff."
    q = GoldenQuestion("G001", "dev", "single", "q?", ("ANC21LA073",),
                       (Evidence("ANC21LA073", quote),))  # fmt: skip
    top = [make_chunk(i, "filler text here") for i in range(1, 11)]
    assert scores(q, top) == {"recall@10": 0.0, "finds": False}
    assert scores(q, [*top[:9], make_chunk(10, quote)])["finds"] is True
    assert scores(q, [*top, make_chunk(11, quote)])["finds"] is False  # rank 11
    off = GoldenQuestion("G047", "dev", "off_topic", "q?")
    assert scores(off, top) == {"recall@10": None, "finds": None}


def load() -> ModuleType:
    spec = importlib.util.spec_from_file_location("eval_rerank", SCRIPT)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_metrics_step_writes_the_gate_only_for_both_sets(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    rs = [rec("G001", "old35", False, True), rec("G003", "old35", False, True),
          rec("G071", "new36", True, True), rec("G092", "new36", True, True)]  # fmt: skip
    path = tmp_path / "rerank_dev_x.json"
    path.write_text(json.dumps({"meta": {"set": "all", "complete": True}, "records": rs}))
    out = tmp_path / "m.json"
    script = load()
    assert script.main(["metrics", "--results", str(path), "--out", str(out)]) == 0
    report = json.loads(out.read_text(encoding="utf-8"))
    assert report["gate_a"]["passed"] is True and "Gate A (D-030b): PASS" in capsys.readouterr().out
    assert compute(rs)["scopes"]["old35"]["finds"]["net"] == 2
    path.write_text(json.dumps({"meta": {"set": "old35", "complete": True}, "records": rs[:2]}))
    assert script.main(["metrics", "--results", str(path), "--out", str(out)]) == 0
    assert json.loads(out.read_text(encoding="utf-8"))["gate_a"]["passed"] is None
    path.write_text(json.dumps({"meta": {"set": "all", "complete": False}, "records": rs}))
    assert script.main(["metrics", "--results", str(path)]) == 1
