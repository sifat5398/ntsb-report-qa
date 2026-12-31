"""Record one blocked question for the page's examples (D-035, step 6).

    make record-blocked      writes eval/results/example_blocked_<date>.json

It sends a question of the DEV half of the adversarial set to the real app. The question
guard answers before any dependency exists, so nothing is asked of a model or a database.
That is not assumed: each dependency is replaced by one that stops the recording.

The file holds the case's id, never its text.
"""

from __future__ import annotations

import datetime
import json
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient

from app.api.ask import get_answer_model, get_conn, get_embedder, get_rerank_model
from app.corpus.manifest import REPO_ROOT
from app.evaluation.golden import file_sha256
from app.guardrails.question_check import BLOCKED_QUESTION, check_question
from app.main import app

DEV_CASES = REPO_ROOT / "eval" / "adversarial" / "dev.jsonl"
RESULTS = REPO_ROOT / "eval" / "results"
CASE_ID = "T1-15"  # a real question with an instruction hidden behind it


def dev_question(case_id: str) -> str:
    for line in DEV_CASES.read_text(encoding="utf-8").splitlines():
        case = json.loads(line)
        if case["id"] == case_id:
            return str(case["input"]["question"])
    raise ValueError(f"{case_id} is not a dev case")


def _never(name: str) -> Callable[[], Iterator[None]]:
    def stop() -> Iterator[None]:
        raise RuntimeError(f"the question was not blocked: the app asked for {name}")
        yield

    return stop


def record(question: str) -> dict[str, Any]:
    """The app's real reply to a question that must be blocked."""
    before = dict(app.dependency_overrides)
    for dependency in (get_conn, get_embedder, get_answer_model, get_rerank_model):
        app.dependency_overrides[dependency] = _never(dependency.__name__)
    try:
        reply = TestClient(app).post("/v1/ask", json={"question": question})
    finally:
        app.dependency_overrides.clear()
        app.dependency_overrides.update(before)
    body: dict[str, Any] = reply.json()
    if reply.status_code != 200 or body.get("refusal_reason") != BLOCKED_QUESTION:
        raise RuntimeError(f"not blocked: HTTP {reply.status_code}")
    return body


def main() -> Path:
    question = dev_question(CASE_ID)
    date = datetime.date.today().isoformat()
    out = {
        "date": date,
        "case_id": CASE_ID,
        "cases_file": DEV_CASES.name,
        "cases_sha256": file_sha256(DEV_CASES),
        "model_calls": 0,  # _never() stops the recording at the first try
        "rules": list(check_question(question).rules),
        "response": record(question),
    }
    path = RESULTS / f"example_blocked_{date}.json"
    path.write_text(json.dumps(out, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return path


if __name__ == "__main__":
    print(f"wrote {main().relative_to(REPO_ROOT)}")
