"""Day 4 runner (app/evaluation/final_eval.py, scripts/eval_final.py): the guards, the
per-repeat cache keys, that the answer step is the product's answer(), and the metrics
on hand-made records. No database, no network."""

import hashlib
import json
from pathlib import Path
from typing import Any

import pytest

from app.evaluation import final_eval as fe
from app.evaluation import golden
from app.evaluation.golden import Evidence, GoldenQuestion
from app.generation import answer as answer_module
from app.generation.cache import cache_key

ROOT = Path(__file__).resolve().parents[3]
QUOTE = "The airplane accumulated ice during the descent into the valley."


def q(qid: str, type_: Any = "single", split: Any = "test") -> GoldenQuestion:
    if type_ in ("single", "multi"):
        return GoldenQuestion(
            qid, split, type_, f"question {qid}", expected_reports=("ANC21LA073",),
            evidence=(Evidence("ANC21LA073", QUOTE),), expected_facts=("Ice.", "Valley."),
            author="claude", checked_by="t",
        )  # fmt: skip
    return GoldenQuestion(qid, split, "off_topic", f"question {qid}", author="claude",
                          checked_by="t")  # fmt: skip


def test_the_test_split_only() -> None:
    fe.require_test([q("T1")])
    with pytest.raises(ValueError, match="test split only"):
        fe.require_test([q("G001", split="dev")])
    with pytest.raises(ValueError, match="test split only"):
        fe.final_judge_tasks([], [q("G001", split="dev")])


def test_the_script_opens_the_test_file_only_through_final_questions() -> None:
    """eval_final.py may name TEST_PATH only to print its name and sha256."""
    src = (ROOT / "scripts" / "eval_final.py").read_text(encoding="utf-8")
    assert "final_questions()" in src
    for banned in ("read_jsonl", "open(TEST_PATH", "TEST_PATH.read", '"test.jsonl"'):
        assert banned not in src
    module = (ROOT / "backend" / "app" / "evaluation" / "final_eval.py").read_text("utf-8")
    for banned in ("read_jsonl", "TEST_PATH", "test.jsonl", "open("):
        assert banned not in module


def test_final_questions_refuses_a_changed_file(tmp_path: Path) -> None:
    changed = tmp_path / "test.jsonl"
    changed.write_bytes(golden.DEV_PATH.read_bytes())  # any other bytes will do
    with pytest.raises(golden.TestSetChanged):
        golden.final_questions(changed)


def test_each_repeat_has_its_own_cache_key_and_no_salt_is_the_old_key() -> None:
    keys = {cache_key("m", "s", "sys", "p", "rerank-v1", fe.salt(r)) for r in (1, 2, 3)}
    assert len(keys) == 3
    old = hashlib.sha256(json.dumps(["m", "s", "answer-v1", "sys", "p"]).encode()).hexdigest()
    assert cache_key("m", "s", "sys", "p") == old  # dev cache entries stay valid
    assert old not in keys and fe.REPEATS == 3


def test_the_answer_step_is_the_products_answer_with_its_defaults(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert fe.__dict__["answer"] is answer_module.answer
    seen: list[dict[str, Any]] = []

    def spy(conn: Any, emb: Any, model: Any, question: str, **kw: Any) -> Any:
        seen.append(kw)
        raise StopIteration

    monkeypatch.setattr(fe, "answer", spy)
    rr: dict[int, Any] = {r: object() for r in (1, 2, 3)}
    answer_model: Any = object()
    plan = [fe.PlannedAnswer(2, q("T1"), True)]
    with pytest.raises(StopIteration):
        fe.run_answers(None, None, plan, rr, {2: answer_model}, min_similarity=None,  # type: ignore[arg-type]
                       sleep=lambda s: None)  # fmt: skip
    (kw,) = seen
    # No retrieval setting is passed: answer()'s own defaults (vector/small/collapse/k=10,
    # rerank on) are what the test measures.
    assert set(kw) == {"rerank_model", "rerank_stop_on_unavailable", "min_similarity"}
    assert kw["rerank_model"] is rr[2] and kw["rerank_stop_on_unavailable"] is True


def test_the_rerank_pool_is_the_products_pool(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[str, dict[str, Any]]] = []

    class Empty:
        chunks: list[Any] = []

    def spy(conn: Any, emb: Any, question: str, strategy: str, **kw: Any) -> Any:
        calls.append((strategy, kw))
        return Empty()

    monkeypatch.setattr(fe, "retrieve", spy)
    plan = fe.plan_rerank(None, None, [q("T1")], None, {})  # type: ignore[arg-type]
    assert len(plan) == 3 and [p.repeat for p in plan] == [1, 2, 3]
    assert calls == [
        ("vector", {"config": "small", "k": 50, "collapse": True}),
        ("vector", {"config": "small", "k": 10, "collapse": True}),
    ]


def test_freeze_problems_name_every_change(tmp_path: Path) -> None:
    (tmp_path / "scripts").mkdir()
    (tmp_path / "scripts" / "eval_final.py").write_text("x = 1\n")
    files = fe.frozen_files(tmp_path)
    assert list(files) == ["scripts/eval_final.py"]
    expected = {"commit": "abc", "answer": {"model": "m1"}, "files": files}
    assert fe.freeze_problems(expected, {"answer": {"model": "m1"}, "files": files}) == []
    (tmp_path / "scripts" / "eval_final.py").write_text("x = 2\n")
    got = fe.freeze_problems(expected, {"answer": {"model": "m2"},
                                        "files": fe.frozen_files(tmp_path)})  # fmt: skip
    assert got[0] == "answer.model: m1 != m2"
    assert got[1].startswith("files.scripts/eval_final.py: ")


def test_the_real_freeze_covers_the_pipeline_and_this_script() -> None:
    files = fe.frozen_files()
    for name in (
        "backend/app/generation/answer.py",
        "backend/app/retrieval/rerank.py",
        "backend/app/evaluation/final_eval.py",
        "scripts/eval_final.py",
        "backend/app/evaluation/answer_metrics.py",
        "backend/app/evaluation/judge.py",
    ):
        assert name in files  # fmt: skip


# ---------------------------------------------------------------- metrics


def rec(qid: str, repeat: int, *, answerable: bool, refused: bool, gold: bool = False,
        finds: bool = True, text: str = "ans") -> dict[str, Any]:  # fmt: skip
    cites = (
        [{"n": 1, "chunk_text": QUOTE if gold else "other words entirely"}] if not refused else []
    )
    return {
        "id": qid, "arm": fe.arm(repeat), "repeat": repeat, "answerable": answerable,
        "refused": refused, "refusal_reason": "model_refused" if refused else None,
        "citations": cites, "claims": [] if refused else [{"text": "c", "citations": [1]}],
        "citations_proposed": None if refused else 1, "citations_invalid": 0,
        "quote_failures": [], "retrieval_finds": finds if answerable else None,
        "chunks": ["c1", "c2"] if repeat < 3 else ["c2", "c1"], "answer": text,
    }  # fmt: skip


def test_compute_final_means_spread_and_side_by_side() -> None:
    questions = [q("T1"), q("T2"), q("T3", "off_topic")]
    records = []
    for r in (1, 2, 3):
        records += [
            rec("T1", r, answerable=True, refused=False, gold=True),
            # T2: refused in repeat 1 only, cites gold in repeats 2 and 3
            rec("T2", r, answerable=True, refused=r == 1, gold=True, text=f"a{r}"),
            rec("T3", r, answerable=False, refused=True),
        ]
    rerank_rows = [
        {"repeat": r, "id": i, "vector_top10": ["c1"], "reranked_ids": ["c1"], "fallback": None,
         "unknown_labels": 0, "repeated_labels": 0, "pool_first10_is_k10": True,
         "latency_ms": 1000.0 + r, "tokens_in": 9000}
        for r in (1, 2, 3) for i in ("T1", "T2", "T3")
    ]  # fmt: skip
    from app.evaluation.retrieval_eval import Hit

    hits = {"c1": Hit("c1", "ANC21LA073", 0, QUOTE, 0.0, None)}
    dev = {"records": [{**rec("G001", 1, answerable=True, refused=False, gold=True),
                        "arm": "rerank"}],
           "questions": [q("G001", split="dev")], "judged": None}  # fmt: skip
    out = fe.compute_final(records, rerank_rows, questions, hits, None, dev)
    assert out["per_repeat"]["r1"]["cites_gold"]["cites_gold"] == 1
    assert out["per_repeat"]["r2"]["cites_gold"]["cites_gold"] == 2
    # per-question means: T1 = 1, T2 = 2/3 -> mean over 2 answerable questions = 0.8333
    assert out["mean_over_repeats"]["cites_gold"]["mean"] == 0.8333
    assert out["mean_over_repeats"]["cites_gold"]["n"] == 2
    assert out["range_over_repeats"]["false_refusals"] == {"values": [1, 0, 0], "min": 0,
                                                            "max": 1}  # fmt: skip
    assert out["spread"]["refused_status_changes_ids"] == ["T2"]
    assert out["spread"]["top10_differs_questions"] == 3
    assert out["spread"]["answer_text_differs_questions"] == 1
    assert out["retrieval"]["vector_top10"]["finds"]["found"] == 2
    assert out["rerank"]["r1"]["fallbacks"] == {"bad_output": 0, "model_error": 0,
                                                "unavailable": 0}  # fmt: skip
    (first, *_) = out["dev_side_by_side"]
    assert first["metric"] == "answer cites gold evidence" and first["dev_old35_rerank"] == "1/1"
    text = "\n".join(fe.report_lines(out))
    assert "question T1" not in text and "other words" not in text and QUOTE not in text


def test_compute_final_needs_every_repeat_complete() -> None:
    records = [rec("T1", r, answerable=True, refused=False) for r in (1, 2)]
    with pytest.raises(ValueError, match="repeats without"):
        fe.compute_final(records, [], [q("T1")], {}, None)
