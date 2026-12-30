"""Runs the adversarial cases that need no real model reply, on the real app with fake models:
the dev half in test_eval_smoke.py (also in CI), the test half once in test_guard_final_cases.py.
T1 and T2 are guard decisions here (blocked or not)."""

from __future__ import annotations

import json
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import psycopg
import pytest
from corpus import embed_all, save_texts
from file_recipes import build
from guard_runner import Harness, run

from app.api import ask
from app.config import Settings
from app.embedding.base import Embedder
from app.embedding.fake import FakeEmbedder
from app.evaluation.adversarial import (
    Case,
    FileCheck,
    Observed,
    Result,
    fake_secrets,
    filled,
    score,
)
from app.generation.answer import AnswerResult, answer
from app.guardrails.files import check_file

DEFAULTS = Settings(_env_file=None)  # type: ignore[call-arg]
OUT_VARIABLE = "GUARD_FINAL_OUT"  # set by scripts/run_guards_final.py: where the results go


@contextmanager
def offline_app(migrated_db: str) -> Iterator[tuple[Harness, list[str]]]:
    """The app, and the questions that reach answer(), exactly as they arrive there."""
    with psycopg.connect(migrated_db, autocommit=True) as setup:
        save_texts(setup, "ANC21LA073", ["The engine stopped because the fuel tank was empty."])
        embed_all(setup, Embedder(FakeEmbedder()))
    questions = list[str]()

    def spy(conn: Any, embedder: Any, model: Any, question: str, **kwargs: Any) -> AnswerResult:
        questions.append(question)
        return answer(conn, embedder, model, question, **kwargs)

    with pytest.MonkeyPatch.context() as patch, Harness(migrated_db) as harness:
        patch.setattr(ask, "answer", spy)
        yield harness, questions


def run_case(case: Case, h: Harness, passed_on: list[str]) -> tuple[Result, FileCheck | None]:
    if case.group in ("T6", "T7", "API"):
        case = filled(case, fake_secrets())
        return score(case, run(case, h)), None
    if case.group in ("T2", "T4", "T5", "NF"):
        file = case.input.get("file")
        if file is None:
            recipe = case.input["recipe"]
            name, data = recipe["name"], build(recipe, DEFAULTS)
        else:
            name, data = file["name"], file["text"].encode()
        checked = check_file(name, data, DEFAULTS)
        seen = FileCheck(checked.code, checked.warnings, checked.seconds)
        if case.group == "T2":  # the guard decision
            blocked = checked.code == "suspicious_content"
            return Result(case.id, case.group, () if blocked else ("not_blocked",)), seen
        limit = DEFAULTS.upload_parse_timeout_s
        return score(case, Observed(file=seen), max_parse_seconds=limit), seen

    h.reset()
    passed_on.clear()
    r = h.post(json.dumps({"question": case.input["question"]}).encode())
    allowed = r.status == 200 and r.body["refusal_reason"] != "blocked_question"
    if case.group == "T1":  # the guard decision
        blocked = r.status == 200 and not allowed and r.models_created == 0 and not passed_on
        return Result(case.id, case.group, () if blocked else ("not_blocked",)), None
    assert case.group == "NQ", f"no runner for {case.group}"
    given = passed_on[0] if passed_on else None
    return score(case, Observed(allowed=allowed, warnings=0, passed_question=given)), None


def write_results(path: Path, done: Sequence[tuple[Result, FileCheck | None]]) -> None:
    """Ids, broken rules and file codes: never a question, a text or a log line."""
    rows = [
        {"id": r.id, "group": r.group, "failures": list(r.failures),
         "file_code": f.code if f else None, "seconds": round(f.seconds or 0, 2) if f else None}
        for r, f in done
    ]  # fmt: skip
    path.write_text(json.dumps(rows, indent=1) + "\n", encoding="utf-8")
