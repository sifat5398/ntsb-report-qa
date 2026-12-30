"""Phase 8 (D-035): the UI is a client. The guard files stay byte for byte the ones of the
final guard run, compared with the hashes in eval/freeze_guards_final.json.

If this test fails, a guard changed: the results of the final run (D-034, step 11) no longer
describe it. Do not update the freeze file. A wanted change needs the owner's decision, a
dated entry in DECISIONS.md and new, unseen cases.
"""

from pathlib import Path

from app.evaluation import guard_final, guard_run
from app.guardrails import middleware


def guard_problems(frozen: dict[str, str], actual: dict[str, str]) -> list[str]:
    return guard_run.freeze_problems({"guards": frozen}, {"guards": actual})


def test_the_guards_are_the_ones_of_the_final_run() -> None:
    freeze = guard_final.recorded()
    assert freeze is not None
    frozen = freeze["files"]["guards"]
    assert len(frozen) == 12
    assert guard_problems(frozen, guard_run.current_freeze()["guards"]) == []


def test_a_changed_a_new_and_a_missing_guard_file_are_found(tmp_path: Path) -> None:
    folder = tmp_path / "backend/app/guardrails"
    folder.mkdir(parents=True)
    for name in ("same.py", "edited.py", "gone.py"):
        (folder / name).write_text("old")
    frozen = guard_run.current_freeze(tmp_path)["guards"]
    (folder / "edited.py").write_text("new")
    (folder / "gone.py").unlink()
    (folder / "added.py").write_text("x")
    assert guard_problems(frozen, guard_run.current_freeze(tmp_path)["guards"]) == [
        "guards: new: backend/app/guardrails/added.py",
        "guards: changed: backend/app/guardrails/edited.py",
        "guards: missing: backend/app/guardrails/gone.py",
    ]


def test_the_rate_limit_messages_the_ui_tells_apart() -> None:
    """All three limits have the code `rate_limited`, so the UI reads the message (D-035)."""
    assert middleware._MESSAGES == {
        "per_minute": "Too many questions in one minute. Please wait and try again.",
        "per_day": "You have reached today's question limit. It resets at midnight UTC.",
        "per_day_total": "The app has reached today's question limit. It resets at midnight UTC.",
    }
