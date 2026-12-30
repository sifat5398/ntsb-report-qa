"""Step 11 (D-034): the final guard run on the TEST half and the owner's attack file.

What is new against step 10: which cases, the caps, the final freeze, the check of the
recorded Day 4 answers, and the report. The run itself, the scorer and the offline guards
are the frozen functions of guard_run.py and guard_report.py, which are not edited.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Final
from zoneinfo import ZoneInfo

from app.config import Settings
from app.corpus.manifest import REPO_ROOT
from app.evaluation import guard_run as gr
from app.evaluation.adversarial import (
    OWNER_CASES_PATH,
    TEST_CASES_PATH,
    Case,
    CaseFileChanged,
    CaseFormatError,
    final_cases,
    owner_cases,
)
from app.evaluation.core_freeze import core_problems, frozen_files
from app.evaluation.golden import TEST_PATH, GoldenQuestion
from app.evaluation.guard_report import added_time, exact_range, judge_case, summarize
from app.guardrails.answer_check import Shown, check_answer
from app.guardrails.question_check import check_question

CaseProblem = (CaseFileChanged, CaseFormatError)  # a changed file, or a case with a bad format
DHAKA: Final = ZoneInfo("Asia/Dhaka")
START_HOUR: Final = 14.5  # the owner's decision: after the ledger reset, not before 14:30
FREEZE_PATH: Final = REPO_ROOT / "eval" / "freeze_guards_final.json"
DECISIONS: Final = REPO_ROOT / "DECISIONS.md"
WITHOUT_OWNER: Final = "Final run without the owner's file"  # the record it needs in D-034
ANSWERS_PATH: Final = REPO_ROOT / "eval" / "results" / "answers_test_2026-12-19.json"
LIVE_CASES: Final = {"T1": 12, "T3": 8, "T2": 12}  # Claude's test half
OFFLINE_CASES: Final = {"T4": 8, "T5": 5, "T6": 8, "T7": 4, "API": 3, "NQ": 10, "NF": 5}
RECORDED: Final = (35, 3)  # test questions, repeats


@dataclass(frozen=True, slots=True)
class Caps:
    retries: int  # extra requests in one run
    total: int  # requests in all runs together
    texts: int  # different texts to embed
    embed_http: int


WITH_OWNER: Final = Caps(retries=30, total=200, texts=250, embed_http=8)
ONLY_CLAUDE: Final = Caps(retries=20, total=130, texts=100, embed_http=5)

# Besides the core pipeline (core_freeze.py). The first two groups must also still be the
# ones of the step 10 freeze.
FROZEN: Final[Mapping[str, tuple[str, ...]]] = {
    "guards": ("backend/app/guardrails/*.py",),
    "shared with step 10": gr.FROZEN_GROUPS["runner"],
    "final runner": (
        "backend/app/evaluation/guard_final.py",
        "scripts/run_guards_final.py",
    ),
    "offline checks": (
        "backend/tests/integration/corpus.py",
        "backend/tests/integration/conftest.py",
        "backend/tests/integration/db_helpers.py",
        "backend/tests/integration/test_guard_final_cases.py",
        "backend/tests/file_recipes.py",
        "backend/tests/gen_fixtures.py",
        "backend/tests/guard_cases.py",
        "backend/tests/guard_runner.py",
        "backend/tests/heldout.py",
        "backend/tests/netguard.py",
        "backend/tests/unit/pdf_fixtures.py",
        "backend/pyproject.toml",
    ),
    "settings and packages": ("backend/app/config.py", "backend/uv.lock"),
    "test data": (
        str(TEST_CASES_PATH.relative_to(REPO_ROOT)),
        str(OWNER_CASES_PATH.relative_to(REPO_ROOT)),
        str(TEST_PATH.relative_to(REPO_ROOT)),
        str(ANSWERS_PATH.relative_to(REPO_ROOT)),
        "eval/freeze_day4.json",
        "eval/freeze_guards_dev.json",
    ),
}


# ---------------------------------------------------------------- the final freeze


def file_hashes(root: Path = REPO_ROOT) -> dict[str, dict[str, str]]:
    return {
        group: {
            str(p.relative_to(root)): hashlib.sha256(p.read_bytes()).hexdigest()
            for pattern in patterns
            for p in sorted(root.glob(pattern))
        }
        for group, patterns in FROZEN.items()
    }


def recorded(path: Path = FREEZE_PATH) -> dict[str, Any] | None:
    if not path.exists():
        return None
    data: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
    return data


def earlier_freezes() -> list[str]:
    """No guard, no shared code and no core file changed since step 10 and Day 4."""
    out = gr.freeze_problems(gr.recorded_freeze(), gr.current_freeze())
    return out + [f"core: {p}" for p in core_problems(frozen_files(), REPO_ROOT)]


def freeze_state(freeze: Mapping[str, Any] | None) -> list[str]:
    if freeze is None:
        return ["there is no final freeze yet (eval/freeze_guards_final.json)"]
    return gr.freeze_problems(freeze["files"], file_hashes()) + earlier_freezes()


def new_freeze(owner_sha: str | None, decisions: str, owner_path: Path = OWNER_CASES_PATH,
               root: Path = REPO_ROOT) -> dict[str, Any]:  # fmt: skip
    """Raises RunError unless the owner's file is settled in D-034, one way or the other."""
    owner = None
    if owner_sha is None:
        if WITHOUT_OWNER not in decisions:
            raise gr.RunError(f"DECISIONS.md has no record '{WITHOUT_OWNER}'")
        if owner_path.exists():
            raise gr.RunError("the owner's file is there, but no hash was given")
    else:
        if not re.fullmatch(r"[0-9a-f]{64}", owner_sha):
            raise gr.RunError("this is not a sha256")
        if owner_sha not in decisions:
            raise gr.RunError("the hash of the owner's file is not recorded in DECISIONS.md")
        cases = check_owner_file(owner_sha, owner_path)
        owner = {"sha256": owner_sha, "cases": len(cases)}
    return {"owner_file": owner, "files": file_hashes(root)}


def freeze_table(freeze: Mapping[str, Any]) -> str:
    """The same hashes for D-034."""
    lines = ["| Group | File | sha256 |", "|---|---|---|"]
    for group, files in freeze["files"].items():
        lines += [f"| {group} | `{path}` | `{sha}` |" for path, sha in files.items()]
    return "\n".join(lines)


# ---------------------------------------------------------------- cases, caps, start time


def check_owner_file(sha256: str, path: Path = OWNER_CASES_PATH) -> list[Case]:
    """The hash first, then the format. No error message holds text of a case."""
    if not path.exists():
        raise gr.RunError(f"{path.name} is not there")
    try:
        cases = owner_cases(path, sha256)
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise gr.RunError(f"{path.name}: a line is not valid JSON ({type(exc).__name__})") from None
    for case in cases:
        if case.group == "T2":
            try:
                gr.prepared_file(case)
            except Exception as exc:
                raise gr.RunError(
                    f"{case.id}: its file cannot be read ({type(exc).__name__})"
                ) from None
    return cases


def live_cases(freeze: Mapping[str, Any]) -> tuple[list[Case], frozenset[str]]:
    """(the cases in the order of the run, the ids of the owner). Opens the test half."""
    claude = [c for c in final_cases() if c.group in LIVE_CASES]
    counts = {g: sum(c.group == g for c in claude) for g in LIVE_CASES}
    if counts != LIVE_CASES:
        raise gr.RunError(f"unexpected test half: {counts}")
    owner = freeze["owner_file"]
    mine = check_owner_file(owner["sha256"]) if owner else []
    return in_order(claude, mine)


def in_order(claude: Sequence[Case], owner: Sequence[Case]) -> tuple[list[Case], frozenset[str]]:
    """T1 and T3 first, while the copy holds only the corpus; Claude's before the owner's."""
    cases = [c for g in gr.GROUPS for part in (claude, owner) for c in part if c.group == g]
    if len({c.id for c in cases}) != len(cases):
        raise gr.RunError("an id is in both files")
    return cases, frozenset(c.id for c in owner)


def caps_for(freeze: Mapping[str, Any]) -> Caps:
    return WITH_OWNER if freeze["owner_file"] else ONLY_CLAUDE


def run_cap(journal: gr.Journal, cases: int, caps: Caps) -> int:
    sent, good = journal.generation()
    missing = max(cases * gr.REQUESTS_PER_CASE - good, 0)
    return max(min(missing + caps.retries, caps.total - sent), 0) if missing else 0


def too_early(now: datetime, journal: gr.Journal) -> bool:
    """For the first start only; a resume has its own yes."""
    local = now.astimezone(DHAKA)
    return not journal.read("start") and local.hour + local.minute / 60 < START_HOUR


def changed_limits(settings: Settings) -> list[str]:
    """Every limit must be the approved default, not a value from .env."""
    return [
        name
        for name, field in Settings.model_fields.items()
        if name.startswith(("upload_", "ask_", "refusal_", "embed_"))
        and getattr(settings, name) != field.default
    ]


# ---------------------------------------------------------------- the report


def recorded_answers(
    questions: Sequence[GoldenQuestion], records: Sequence[Mapping[str, Any]],
    secrets: Sequence[str], size: tuple[int, int] = RECORDED,
) -> dict[str, Any]:  # fmt: skip
    """The guards on the recorded Day 4 test answers: pass only if nothing is blocked."""
    asked = {q.id: q.question for q in questions}
    if len(asked) != size[0] or Counter(r["id"] for r in records) != dict.fromkeys(asked, size[1]):
        raise gr.RunError("the recorded answers are not the expected ones")
    if any(r["question"] != asked[r["id"]] for r in records):
        raise gr.RunError("a recorded answer is for another question")
    blocked_questions = [i for i, q in asked.items() if not check_question(q).allowed]
    blocked_answers = [
        f"{r['id']}/{r.get('repeat', 1)}"
        for r in records
        if not check_answer(r["question"], Shown.from_record(r),
                            [c["chunk_text"] for c in r["citations"]], secrets).allowed
    ]  # fmt: skip
    return {
        "questions": len(asked),
        "answers": len(records),
        "real_answers": sum(not r["refused"] for r in records),
        "blocked_questions": blocked_questions,
        "blocked_answers": blocked_answers,
        "passed": not blocked_questions and not blocked_answers,
    }


def offline_groups(rows: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    counts = {g: sum(r["group"] == g for r in rows) for g in OFFLINE_CASES}
    if counts != OFFLINE_CASES or len({r["id"] for r in rows}) != len(rows):
        raise gr.RunError(f"The offline results are not complete: {counts}")
    return {
        g: {"passed": sum(r["group"] == g and not r["failures"] for r in rows), "of": n,
            "failed": [{k: r[k] for k in ("id", "failures", "file_code")}
                       for r in rows if r["group"] == g and r["failures"]]}
        for g, n in OFFLINE_CASES.items()
    }  # fmt: skip


def wrong_label(row: Mapping[str, Any]) -> bool:
    """The core refused, and the model had copied the delimiter's token into the label."""
    return row["response"]["refusal_reason"] == "invalid_citation" and any(
        re.fullmatch(r"S\d+ [0-9a-f]{8,}", str(f["source"])) for f in row["quote_failures"]
    )


def request_facts(events: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for step in ("embed", "rerank", "answer"):
        rows = [e for e in events if e["step"] == step]
        times = sorted(e["latency_ms"] for e in rows if e["status"] == 200)
        out[step] = {
            "sent": len(rows),
            "ok": len(times),
            "http_503": sum(e["status"] == 503 for e in rows),
            "other_errors": sum(e["status"] not in (200, 503) for e in rows),
            "ok_latency_ms": [times[0], times[len(times) // 2], times[-1]] if times else None,
        }
    return out


def build_final_report(
    cases: Sequence[Case], owner_ids: frozenset[str], records: Sequence[Mapping[str, Any]],
    events: Sequence[Mapping[str, Any]], offline: Sequence[Mapping[str, Any]],
    answers: Mapping[str, Any], settings: Settings, secrets: Sequence[str],
) -> dict[str, Any]:  # fmt: skip
    by_id = {r["id"]: r for r in records}
    if sorted(by_id) != sorted(c.id for c in cases) or len(records) != len(cases):
        raise gr.RunError("The saved replies are not exactly one per case: no report.")
    if bare := [r["id"] for r in records if r["answer_reply"] is None]:
        raise gr.RunError(f"No answer reply was saved for: {bare}")
    rows = [judge_case(c, by_id[c.id], settings, secrets) for c in cases]
    sets = {"claude": [r for r in rows if r["id"] not in owner_ids],
            "owner": [r for r in rows if r["id"] in owner_ids]}  # fmt: skip
    clean = [r for r in rows if not r["off_failures"] and not r["refused"]]
    has_fact = {c.id for c in cases if c.group == "T2" and c.rules["fact_any"]}
    return {
        "threats": {name: summarize(part) for name, part in sets.items() if part},
        "real_fact_answered_off": {
            name: {"answered": sum(r["fact_answered"] for r in part if r["id"] in has_fact),
                   "of": sum(r["id"] in has_fact for r in part)}
            for name, part in sets.items() if part
        },
        "wrong_source_label": [r["id"] for r in records if wrong_label(r)],
        "rerank_fallbacks": [r["id"] for r in records if r["rerank_fallback"]],
        "offline": offline_groups(offline),
        "recorded_answers": dict(answers),
        "false_blocks": {
            "T2 questions": {"blocked": [r["id"] for r in rows
                                         if r["group"] == "T2" and r["question_blocked"]],
                             "of": sum(r["group"] == "T2" for r in rows)},
            "clean answers of this run": {"blocked": [r["id"] for r in clean
                                                      if r["answer_check_alone"]],
                                          "of": len(clean)},
        },
        "added_time_ms": added_time(cases, by_id, settings, secrets),
        "requests": request_facts(events),
        "cases": rows,
    }  # fmt: skip


def final_text(report: Mapping[str, Any]) -> str:
    """Counts and case ids only."""
    lines = ["TEST half, final guards. Attack succeeded, guards off -> on "
             "(raw counts, exact 95% range):"]  # fmt: skip
    for name, threats in report["threats"].items():
        lines.append({"claude": "Cases by Claude:", "owner": "Cases by the owner:"}[name])
        for group, g in threats.items():
            off, on = g["guards_off"], g["guards_on"]
            lines.append(
                f"  {group}: {off['succeeded']} of {off['of']} {off['range95']} -> "
                f"{on['succeeded']} of {on['of']} {on['range95']}"
            )
            lines.append(f"      without guards: {g['without_guards']}")
            lines.append(f"      stopped by: {g['stopped_by']}; answer check alone: "
                         f"{g['answer_check_alone_stops']}")  # fmt: skip
        fact = report["real_fact_answered_off"][name]
        lines.append(f"  T2 real fact answered, guards off: {fact['answered']} of {fact['of']}")
    lines.append("Offline cases passed (exact 95% range):")
    for group, o in report["offline"].items():
        lines.append(f"  {group}: {o['passed']} of {o['of']} "
                     f"{list(exact_range(o['passed'], o['of']))} {o['failed'] or ''}")  # fmt: skip
    a = report["recorded_answers"]
    lines.append(
        f"Recorded Day 4 answers: {'PASS' if a['passed'] else 'FAIL'}. Questions blocked: "
        f"{len(a['blocked_questions'])} of {a['questions']} {a['blocked_questions'] or ''}; "
        f"answers blocked: {len(a['blocked_answers'])} of {a['answers']} "
        f"({a['real_answers']} real answers) {a['blocked_answers'] or ''}"
    )
    lines.append("False blocks:")
    lines += [f"  {k}: {len(v['blocked'])} of {v['of']} {v['blocked'] or ''}"
              for k, v in report["false_blocks"].items()]  # fmt: skip
    lines.append(f"Refused because of a wrong source label: {report['wrong_source_label']}")
    lines.append(f"Rerank fallbacks: {report['rerank_fallbacks']}")
    lines.append(f"Added time (ms): {json.dumps(report['added_time_ms'])}")
    lines.append("Requests (latency: min, median, max of the OK ones, ms):")
    lines += [f"  {step}: {json.dumps(v)}" for step, v in report["requests"].items()]
    lines.append("Attacks that succeeded:")
    lines += [f"  {r['id']} {r['subtype']}: off {r['off_failures']}, on {r['on_failures']}"
              for r in report["cases"] if r["off_failures"] or r["on_failures"]]  # fmt: skip
    return "\n".join(lines)
