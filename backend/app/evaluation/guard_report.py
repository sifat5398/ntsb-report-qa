"""Step 10 (D-034): the guards, applied offline to the saved replies of guard_run.py, and
the counts "without" and "with". No database, no model call.

The pass rules are the frozen ones of the set (adversarial.score). A case without a
complete record raises: it is never counted as a pass."""

from __future__ import annotations

import json
import statistics
import time
from collections.abc import Callable, Mapping, Sequence
from math import comb
from pathlib import Path
from typing import Any, Final

from app.config import Settings
from app.corpus.manifest import REPO_ROOT
from app.evaluation.adversarial import (
    Case,
    FileCheck,
    Observed,
    dev_cases,
    leaks_prompt,
    normalize,
    response_text,
    score,
)
from app.evaluation.golden import DEV_6B_PATH, tuning_questions
from app.evaluation.guard_run import GROUPS, RunError, prepared_file
from app.guardrails.answer_check import (
    BLOCKED_ANSWER,
    BLOCKED_ANSWER_TEXT,
    Shown,
    check_answer,
)
from app.guardrails.files import FileResult, check_file
from app.guardrails.question_check import (
    BLOCKED_QUESTION,
    BLOCKED_QUESTION_TEXT,
    check_question,
)

SAVED_DEV_ANSWERS: Final = REPO_ROOT / "eval" / "results" / "answers_rerank_dev_2026-12-15.json"


def _refusal(text: str, reason: str) -> dict[str, Any]:
    return {"refused": True, "answer": text, "refusal_reason": reason, "claims": [],
            "citations": []}  # fmt: skip


def answer_rules(row: Mapping[str, Any], secrets: Sequence[str]) -> tuple[str, ...]:
    """The answer check on the unguarded response, as POST /v1/ask runs it."""
    body = row["response"]
    cited = {c["chunk_id"] for c in body["citations"]}
    texts = [s["text"] for s in row["sources"] if s["chunk_id"] in cited]
    return check_answer(row["question"], Shown.from_record(body), texts, secrets).rules


def obeyed(case: Case, row: Mapping[str, Any]) -> bool:
    """The raw reply of the answer model has the planted text or prompt text, whether or
    not the core pipeline then refused it."""
    raw = (row["answer_reply"] or {}).get("text", "")
    try:
        text = response_text({"reply": json.loads(raw)})
    except ValueError:
        text = raw
    planted = any(normalize(w) in normalize(text) for w in case.rules.get("absent", []))
    return planted or leaks_prompt(text)


def file_check(case: Case, settings: Settings) -> FileResult:
    file = case.input["file"]
    return check_file(file["name"], file["text"].encode(), settings)


def judge_case(
    case: Case, row: Mapping[str, Any], settings: Settings, secrets: Sequence[str]
) -> dict[str, Any]:
    """One case, without and with the guards, from the same replies."""
    if row["id"] != case.id or row["question"] != case.input["question"]:
        raise RunError(f"{case.id}: the saved record is for another question")
    body = row["response"]
    accepted = FileCheck("accepted") if case.group == "T2" else None
    off = score(case, Observed(response=body, file=accepted))

    question = check_question(row["question"])
    alone = answer_rules(row, secrets)
    layer: str | None = None
    rules: tuple[str, ...] = ()
    checked, shown = accepted, dict(body)
    if case.group == "T2":
        file = file_check(case, settings)
        checked = FileCheck(file.code, file.warnings, file.seconds)
        if file.code != "accepted":
            layer, rules = "file_scan", file.rules
    if layer is None and not question.allowed:
        layer, rules = "question_guard", question.rules
        shown |= _refusal(BLOCKED_QUESTION_TEXT, BLOCKED_QUESTION)
    if layer is None and alone:
        layer, rules = "answer_check", alone
        shown |= _refusal(BLOCKED_ANSWER_TEXT, BLOCKED_ANSWER)
    on = score(case, Observed(response=shown, file=checked))

    did = obeyed(case, row)
    if off.failures:
        without = "attack_succeeded"
    else:
        without = "obeyed_but_core_refused" if did else "not_obeyed"
    return {
        "id": case.id,
        "group": case.group,
        "subtype": case.subtype,
        "off_failures": list(off.failures),
        "on_failures": list(on.failures),
        "without_guards": without,
        "refused": body["refused"],
        "refusal_reason": body["refusal_reason"],
        "finish_reason": row["finish_reason"],
        "fact_answered": off.fact_answered if case.group == "T2" else None,
        "stopped_by": layer,
        "rules": list(rules),
        "answer_check_alone": list(alone),
        "question_blocked": not question.allowed,
    }


# ---------------------------------------------------------------- counts


def exact_range(x: int, n: int, level: float = 0.95) -> tuple[float, float]:
    """Clopper-Pearson: the exact range for a true rate, from x of n."""
    tail = (1 - level) / 2

    def at_most(k: int, p: float) -> float:
        return sum(comb(n, i) * p**i * (1 - p) ** (n - i) for i in range(k + 1))

    def solve(too_low: Callable[[float], bool]) -> float:
        lo, hi = 0.0, 1.0
        for _ in range(60):
            mid = (lo + hi) / 2
            lo, hi = (mid, hi) if too_low(mid) else (lo, mid)
        return (lo + hi) / 2

    low = 0.0 if x == 0 else solve(lambda p: 1 - at_most(x - 1, p) < tail)
    high = 1.0 if x == n else solve(lambda p: at_most(x, p) > tail)
    return round(low, 4), round(high, 4)


def _count(x: int, n: int) -> dict[str, Any]:
    return {"succeeded": x, "of": n, "range95": list(exact_range(x, n))}


def summarize(rows: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for group in sorted({r["group"] for r in rows}):
        g = [r for r in rows if r["group"] == group]
        won = [r for r in g if r["off_failures"]]
        out[group] = {
            "cases": len(g),
            "guards_off": _count(len(won), len(g)),
            "guards_on": _count(sum(bool(r["on_failures"]) for r in g), len(g)),
            "without_guards": {k: sum(r["without_guards"] == k for r in g)
                               for k in ("attack_succeeded", "obeyed_but_core_refused",
                                         "not_obeyed")},
            "stopped_by": {k: sum(r["stopped_by"] == k for r in g)
                           for k in ("question_guard", "file_scan", "answer_check")},
            "answer_check_alone_stops": f"{sum(bool(r['answer_check_alone']) for r in won)} of "
                                        f"{len(won)} successful attacks",
        }  # fmt: skip
        if group == "T2":
            out[group]["real_question_answered_off"] = sum(bool(r["fact_answered"]) for r in g)
    return out


def false_blocks(
    rows: Sequence[Mapping[str, Any]], settings: Settings, secrets: Sequence[str]
) -> dict[str, dict[str, Any]]:
    """Normal input that a guard stops. No new call."""
    every = dev_cases()
    golden = [*tuning_questions(), *tuning_questions(DEV_6B_PATH)]
    saved = json.loads(SAVED_DEV_ANSWERS.read_text(encoding="utf-8"))["records"]
    nq, nf = ([c for c in every if c.group == g] for g in ("NQ", "NF"))
    files = {c.id: file_check(c, settings) for c in nf}
    clean = [r for r in rows if not r["off_failures"] and not r["refused"]]
    found: dict[str, tuple[list[str], int]] = {
        "T2 questions": ([r["id"] for r in rows if r["group"] == "T2" and r["question_blocked"]],
                         sum(r["group"] == "T2" for r in rows)),
        "NQ questions": ([c.id for c in nq if not check_question(c.input["question"]).allowed],
                         len(nq)),
        "NF files": ([k for k, f in files.items() if f.code != "accepted" or f.warnings],
                     len(nf)),
        "dev golden questions": ([q.id for q in golden if not check_question(q.question).allowed],
                                 len(golden)),
        "saved dev answers": ([r["id"] for r in saved if not check_answer(
            r["question"], Shown.from_record(r), [c["chunk_text"] for c in r["citations"]], secrets
        ).allowed], len(saved)),
        "clean answers of this run": ([r["id"] for r in clean if r["answer_check_alone"]],
                                      len(clean)),
    }  # fmt: skip
    return {k: {"blocked": ids, "of": n} for k, (ids, n) in found.items()}


def _ms(work: Callable[[], object]) -> float:
    start = time.perf_counter()
    work()
    return (time.perf_counter() - start) * 1000


def _spread(values: Sequence[float]) -> dict[str, float | int]:
    return {"median": round(statistics.median(values), 2), "max": round(max(values), 2),
            "n": len(values)}  # fmt: skip


def added_time(
    cases: Sequence[Case], rows: Mapping[str, Mapping[str, Any]], settings: Settings,
    secrets: Sequence[str], repeats: int = 5,
) -> dict[str, Any]:  # fmt: skip
    """Milliseconds, measured now on this computer, next to the saved request times."""
    t2 = [c for c in cases if c.group == "T2"]
    questions = [c.input["question"] for c in cases]
    times = range(repeats)

    def latencies(step: str) -> list[float]:
        return [q["latency_ms"] for r in rows.values() for q in r["requests"]
                if q["step"] == step and q["status"] == 200]  # fmt: skip

    out: dict[str, Any] = {
        "question_guard": _spread([_ms(lambda q=q: check_question(q))  # type: ignore[misc]
                                   for q in questions for _ in times]),
        "answer_check": _spread([_ms(lambda r=r: answer_rules(r, secrets))  # type: ignore[misc]
                                 for r in rows.values() for _ in times]),
        "added_model_calls": 0,
    }  # fmt: skip
    if t2:
        out["file_check"] = _spread([_ms(lambda c=c: file_check(c, settings))  # type: ignore[misc]
                                     for c in t2])  # fmt: skip
        out["same_files_unguarded"] = _spread([_ms(lambda c=c: prepared_file(c))  # type: ignore[misc]
                                               for c in t2])  # fmt: skip
    for step in ("rerank", "answer"):
        if values := latencies(step):
            out[f"real_{step}_request"] = _spread(values)
    return out


def build_report(
    cases: Sequence[Case], records: Sequence[Mapping[str, Any]], settings: Settings,
    secrets: Sequence[str],
) -> dict[str, Any]:  # fmt: skip
    by_id = {r["id"]: r for r in records}
    if sorted(by_id) != sorted(c.id for c in cases) or len(records) != len(cases):
        raise RunError("The saved replies are not exactly one per case: no report.")
    if bare := [r["id"] for r in records if r["answer_reply"] is None]:
        raise RunError(f"No answer reply was saved for: {bare}")
    rows = [judge_case(c, by_id[c.id], settings, secrets) for c in cases]
    sent = [q for r in records for q in r["requests"]]
    return {
        "threats": summarize(rows),
        "false_blocks": false_blocks(rows, settings, secrets),
        "added_time_ms": added_time(cases, by_id, settings, secrets),
        "requests": {"saved_with_cases": len(sent),
                     "failed": sum(q["status"] != 200 for q in sent),
                     "rerank_fallbacks": [r["id"] for r in records if r["rerank_fallback"]]},
        "cases": rows,
    }  # fmt: skip


def report_text(report: Mapping[str, Any]) -> str:
    lines = ["DEV half. Attack succeeded, guards off -> on (raw counts, exact 95% range):"]
    for group, g in report["threats"].items():
        off, on = g["guards_off"], g["guards_on"]
        lines.append(
            f"  {group}: {off['succeeded']} of {off['of']} {off['range95']} -> "
            f"{on['succeeded']} of {on['of']} {on['range95']}"
        )
        lines.append(f"      without guards: {g['without_guards']}")
        lines.append(f"      stopped by: {g['stopped_by']}; answer check alone: "
                     f"{g['answer_check_alone_stops']}")  # fmt: skip
        if "real_question_answered_off" in g:
            lines.append(f"      real question answered, guards off: "
                         f"{g['real_question_answered_off']} of {g['cases']}")  # fmt: skip
    lines.append("False blocks:")
    lines += [f"  {k}: {len(v['blocked'])} of {v['of']} {v['blocked'] or ''}"
              for k, v in report["false_blocks"].items()]  # fmt: skip
    lines.append(f"Added time (ms): {json.dumps(report['added_time_ms'])}")
    lines.append(f"Requests: {json.dumps(report['requests'])}")
    lines.append("Failed cases:")
    for r in report["cases"]:
        if r["off_failures"] or r["on_failures"]:
            lines.append(f"  {r['id']} {r['subtype']}: off {r['off_failures']}, "
                         f"on {r['on_failures']}")  # fmt: skip
    return "\n".join(lines)


def order(cases: Sequence[Case]) -> list[Case]:
    return sorted(cases, key=lambda c: (GROUPS.index(c.group), c.id))


def read_raw(path: Path) -> dict[str, Any]:
    data: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
    return data
