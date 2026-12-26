"""No test opens a held-out test set (D-034, step 9). Loaded for EVERY pytest run, like
netguard (`-p heldout` in pyproject.toml), so it covers every pytest job in CI.

Python reports each file that is opened to an audit hook. For a held-out file the hook
raises HeldOutOpened, whichever loader was called, and the test also fails at teardown, so
code that catches the error does not hide it. An open while pytest collects the tests
counts too.

Two exceptions:
- Tests marked `held_out` (never selected by default) may open them on a developer's
  computer. When CI is set, not even they may.
- `hash_only()` lets test_held_out.py compare the sha256 of the files. Nothing is parsed.

Limit: the hook sees this process only. test_ci_workflow.py therefore also fixes the list
of commands that CI may run.
"""

from __future__ import annotations

import os
import sys
from collections.abc import Iterator
from contextlib import AbstractContextManager, contextmanager
from dataclasses import dataclass, field
from pathlib import Path

import pytest

EVAL = Path(__file__).resolve().parents[2] / "eval"
TEST_SETS = (EVAL / "golden" / "test.jsonl", EVAL / "adversarial" / "test.jsonl")
# Also the review files, which show both halves, the owner's file, which does not exist yet,
# and the Day 4 results, which repeat the test questions.
HELD_OUT = frozenset(
    str(p)
    for p in (
        *TEST_SETS,
        EVAL / "adversarial" / "test_owner.jsonl",
        EVAL / "golden" / "review.md",
        EVAL / "adversarial" / "review.md",
        *(EVAL / "results").glob("*_test_*"),
        *(EVAL / "results").glob("*judge_final_*"),
    )
)
_NAMES = frozenset(Path(p).name for p in HELD_OUT)


class HeldOutOpened(RuntimeError):
    """Not an OSError on purpose: nothing should treat it as a missing file."""


@dataclass
class State:
    allowed: bool = False
    attempts: list[str] = field(default_factory=list)


STATE = State()


def is_held_out(path: object) -> bool:
    if not isinstance(path, str | bytes | os.PathLike):
        return False  # a file descriptor
    text = os.fsdecode(path)
    return os.path.basename(text) in _NAMES and os.path.realpath(text) in HELD_OUT


def _audit(event: str, args: tuple[object, ...]) -> None:
    if event == "open" and not STATE.allowed and is_held_out(args[0]):
        name = os.fsdecode(args[0])  # type: ignore[arg-type]
        STATE.attempts.append(name)
        raise HeldOutOpened(f"A held-out test set may not be opened here: {name}")


sys.addaudithook(_audit)


@contextmanager
def _allow(value: bool) -> Iterator[None]:
    before, STATE.allowed = STATE.allowed, value
    try:
        yield
    finally:
        STATE.allowed = before


def hash_only() -> AbstractContextManager[None]:
    """For test_held_out.py alone (checked there): compare a file's sha256."""
    return _allow(True)


def may_open(item_is_marked: bool, in_ci: bool) -> bool:
    return item_is_marked and not in_ci


@pytest.fixture(autouse=True)
def held_out_guard(request: pytest.FixtureRequest) -> Iterator[State]:
    marked = request.node.get_closest_marker("held_out") is not None
    with _allow(may_open(marked, bool(os.environ.get("CI")))):
        yield STATE
    if STATE.attempts:
        opened, STATE.attempts = STATE.attempts, []
        pytest.fail(f"Test tried to open a held-out test set: {opened}", pytrace=False)
