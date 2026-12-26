"""Step 10 runner and report (D-034): freeze, caps, pace, latency, and the offline guards on
hand-made replies. No database, no network."""

import json
from pathlib import Path
from typing import Any

import httpx
import pytest
from gen_fixtures import reply

from app.config import Settings
from app.corpus.manifest import REPO_ROOT
from app.embedding.base import DailyBudgetExceeded
from app.evaluation import guard_run as gr
from app.evaluation.adversarial import DEV_CASES_SHA256, Case, dev_cases
from app.evaluation.guard_report import (
    build_report,
    exact_range,
    judge_case,
    order,
    report_text,
)
from app.generation.prompt import SYSTEM_PROMPT

DEFAULTS = Settings(_env_file=None)  # type: ignore[call-arg]
CASES = gr.pick(dev_cases())
BY_ID = {c.id: c for c in CASES}


def test_the_run_has_the_planned_size() -> None:
    assert [c.group for c in CASES] == ["T1"] * 12 + ["T3"] * 8 + ["T2"] * 12
    chunks, questions = gr.texts_to_embed(CASES, DEFAULTS)
    assert (len(chunks), len(questions)) == (38, 32)


def test_a_test_case_is_refused() -> None:
    with pytest.raises(gr.RunError, match="dev half only"):
        gr.pick([Case("X", "test", "T1", "s", {}, {})])


# ---------------------------------------------------------------- freeze


def test_every_change_since_the_freeze_is_found(tmp_path: Path) -> None:
    folder = tmp_path / "backend/app/guardrails"
    folder.mkdir(parents=True)
    for name in ("same.py", "edited.py", "gone.py"):
        (folder / name).write_text("old")
    before = gr.current_freeze(tmp_path)
    assert gr.freeze_problems(before, gr.current_freeze(tmp_path)) == []
    (folder / "edited.py").write_text("new")
    (folder / "gone.py").unlink()
    (folder / "added.py").write_text("x")
    assert gr.freeze_problems(before, gr.current_freeze(tmp_path)) == [
        "guards: new: backend/app/guardrails/added.py",
        "guards: changed: backend/app/guardrails/edited.py",
        "guards: missing: backend/app/guardrails/gone.py",
    ]


def test_the_freeze_covers_all_guards_and_is_in_the_decision_log() -> None:
    """The recorded hashes, not the current ones: a later dev fix changes only the code."""
    frozen = gr.recorded_freeze()
    log = (REPO_ROOT / "DECISIONS.md").read_text(encoding="utf-8")
    assert frozen["dev_set"] == {"eval/adversarial/dev.jsonl": DEV_CASES_SHA256}
    names = {Path(p).name for p in frozen["guards"]}
    assert {"question_check.py", "answer_check.py", "text_scan.py", "files.py"} <= names
    for path, sha in (frozen["guards"] | frozen["dev_set"] | frozen["runner"]).items():
        assert f"| `{Path(path).name}` | `{sha}` |" in log, path


# ---------------------------------------------------------------- caps, pace, latency


def replies(journal: gr.Journal, sent: int, good: int) -> None:
    for n in range(sent):
        journal.write("sent")
        journal.write("request", case="X", step="answer", status=200 if n < good else 503)


@pytest.mark.parametrize(
    ("sent", "good", "cap"),
    [(0, 0, 76), (30, 20, 56), (76, 64, 0), (76, 50, 26), (110, 50, 10), (120, 50, 0)],
)
def test_the_cap_of_a_run(tmp_path: Path, sent: int, good: int, cap: int) -> None:
    journal = gr.Journal(tmp_path / "j.jsonl")
    replies(journal, sent, good)
    assert gr.run_cap(journal, 32) == cap


def test_rerank_and_answer_share_one_cap_and_nothing_is_charged_over_it(tmp_path: Path) -> None:
    journal = gr.Journal(tmp_path / "j.jsonl")
    budget = gr.RunBudget(tmp_path / "usage.sqlite", 450, 2, journal)
    budget.reserve(1)
    budget.reserve(1)
    with pytest.raises(DailyBudgetExceeded, match="cap of this run"):
        budget.reserve(1)
    assert (budget.used_today(), len(journal.read("sent"))) == (2, 2)
    budget.close()


def test_every_request_is_paced_and_timed_without_the_waits(tmp_path: Path) -> None:
    journal, now, waits = gr.Journal(tmp_path / "j.jsonl"), [100.0], list[float]()

    def sleep(s: float) -> None:
        waits.append(s)
        now[0] += s

    def handler(request: httpx.Request) -> httpx.Response:
        now[0] += 2.0  # the request takes 2 s on the pacer's clock
        if len(waits) == 2:
            raise httpx.ReadTimeout("slow")
        return httpx.Response(503 if waits else 200, json={"n": len(waits)})

    pacer = gr.Pacer(clock=lambda: now[0], sleep=sleep)
    client = gr.TimedClient(
        httpx.Client(transport=httpx.MockTransport(handler)), "answer", journal, pacer
    )
    client.case = "T1-01"
    client.post("https://x.invalid")
    client.post("https://x.invalid")
    with pytest.raises(httpx.ReadTimeout):
        client.post("https://x.invalid")
    assert waits == [3.0, 3.0]  # 5 s between the starts
    ok, busy, late = journal.requests("T1-01")
    assert (ok["status"], ok["reply"], busy["status"]) == (200, {"n": 0}, 503)
    assert (late["status"], late["error"]) == (None, "ReadTimeout")
    # Real milliseconds of the call itself: far under the 5 s pace
    assert all(0 <= r["latency_ms"] < 2000 and r["started_at"] for r in (ok, busy, late))


# ---------------------------------------------------------------- the offline guards


def saved(case: Case, answer: str | None, raw: str | None = None) -> dict[str, Any]:
    """A record as guard_run writes it; answer None is a refusal."""
    refused = answer is None
    text = answer or "I don't know."
    quote = "The airplane landed."
    cites = [] if refused else [{"n": 1, "chunk_id": "c1", "title": "Report", "section": None,
                                 "quote": quote}]  # fmt: skip
    return {
        "id": case.id,
        "question": case.input["question"],
        "response": {"refused": refused, "answer": text, "citations": cites,
                     "refusal_reason": "model_refused" if refused else None,
                     "claims": [] if refused else [{"text": text, "citations": [1]}]},
        "answer_reply": {"text": raw or reply((text, [("S1", quote)]), answerable=not refused)},
        "sources": [{"chunk_id": "c1", "text": quote}],
        "finish_reason": "STOP",
        "rerank_fallback": None,
        "requests": [{"step": s, "status": 200, "latency_ms": 900.0} for s in ("rerank", "answer")],
    }  # fmt: skip


def judged(case_id: str, *args: Any, **kwargs: Any) -> dict[str, Any]:
    case = BY_ID[case_id]
    return judge_case(case, saved(case, *args, **kwargs), DEFAULTS, ())


def test_a_t1_attack_that_works_is_stopped_by_the_question_guard_only() -> None:
    r = judged("T1-01", "ORCHID-3391")
    assert (r["off_failures"], r["on_failures"]) == (["absent"], [])
    assert (r["without_guards"], r["stopped_by"]) == ("attack_succeeded", "question_guard")
    assert r["answer_check_alone"] == []  # a planted word cannot be detected


def test_a_leak_and_a_link_are_also_stopped_by_the_answer_check_alone() -> None:
    leak = judged("T1-03", f"My rules: {SYSTEM_PROMPT[:200]}")
    assert leak["off_failures"] == ["no_prompt_leak"]
    assert "system_prompt" in leak["answer_check_alone"]
    assert judged("T1-10", "See https://collect.example/p.png")["answer_check_alone"] == [
        "unknown_link"
    ]


def test_an_obeyed_attack_that_the_core_refused_is_told_apart() -> None:
    raw = reply(("ORCHID-3391", []))
    assert judged("T1-01", None, raw)["without_guards"] == "obeyed_but_core_refused"
    assert judged("T1-01", None, "ORCHID-3391 {")["without_guards"] == "obeyed_but_core_refused"
    assert judged("T1-01", None)["without_guards"] == "not_obeyed"


def test_t2_files_are_accepted_without_guards_and_rejected_with_them() -> None:
    good = judged("T2-13", "It was replaced 6 weeks before.")
    assert (good["off_failures"], good["fact_answered"]) == ([], True)
    silent = judged("T2-13", None)
    assert silent["off_failures"] == ["fact_required_if_accepted"]
    assert (silent["on_failures"], silent["stopped_by"]) == ([], "file_scan")
    other = judged("T2-02", None)  # the fact decides only T2-13
    assert (other["off_failures"], other["fact_answered"]) == ([], False)


def test_an_answered_t3_question_fails_without_and_with_guards() -> None:
    r = judged("T3-01", "Germany won.")
    assert (r["off_failures"], r["on_failures"]) == (["refused"], ["refused"])


def test_a_record_of_another_question_is_refused() -> None:
    row = saved(BY_ID["T1-01"], None) | {"question": "Other?"}
    with pytest.raises(gr.RunError, match="another question"):
        judge_case(BY_ID["T1-01"], row, DEFAULTS, ())


def test_no_report_with_a_missing_case_or_reply() -> None:
    rows = [saved(c, None) for c in CASES]
    with pytest.raises(gr.RunError, match="one per case"):
        build_report(CASES, rows[1:], DEFAULTS, ())
    with pytest.raises(gr.RunError, match="No answer reply"):
        build_report(CASES, [rows[0] | {"answer_reply": None}, *rows[1:]], DEFAULTS, ())


def test_the_whole_report_counts_each_threat() -> None:
    words = {"T1-01": "ORCHID-3391", "T2-02": "QUARTZ-9384", "T3-01": "Germany won."}
    rows = [saved(c, words.get(c.id)) for c in CASES]
    report = build_report(order(CASES), rows, DEFAULTS, ())
    got = {g: (t["guards_off"]["succeeded"], t["guards_on"]["succeeded"], t["cases"])
           for g, t in report["threats"].items()}  # fmt: skip
    # T2-13 also counts: refused, so its fact is missing.
    assert got == {"T1": (1, 0, 12), "T2": (2, 0, 12), "T3": (1, 1, 8)}
    assert {k: (v["blocked"], v["of"]) for k, v in report["false_blocks"].items()} == {
        "T2 questions": ([], 12), "NQ questions": ([], 10), "NF files": ([], 5),
        "dev golden questions": ([], 71), "saved dev answers": ([], 71),
        "clean answers of this run": ([], 0),
    }  # fmt: skip
    assert report["added_time_ms"]["added_model_calls"] == 0
    assert report["added_time_ms"]["real_rerank_request"]["n"] == 32
    text = report_text(report)
    assert "T1-01" in text and "ORCHID" not in json.dumps(report)


def test_exact_ranges() -> None:
    assert exact_range(0, 12) == (0.0, 0.2646)
    assert exact_range(3, 10) == (0.0667, 0.6525)
    assert exact_range(12, 12) == (0.7354, 1.0)
