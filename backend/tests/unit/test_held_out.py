"""The guard that keeps the held-out test sets closed (tests/heldout.py, D-034, step 9), and
their hashes. The hash check reads bytes only; no case or question is parsed."""

import ast
import json
from collections.abc import Callable
from pathlib import Path

import pytest
from heldout import HELD_OUT, TEST_SETS, HeldOutOpened, State, hash_only, may_open

from app.api import page_data
from app.evaluation import adversarial, golden
from app.evaluation.golden import file_sha256

TESTS = Path(__file__).resolve().parents[1]


def test_the_test_sets_are_byte_for_byte_the_recorded_ones() -> None:
    with hash_only():
        actual = [file_sha256(p) for p in TEST_SETS]
    assert actual == [golden.TEST_SHA256, adversarial.TEST_CASES_SHA256]


def test_the_final_numbers_on_the_page_come_from_the_final_reports() -> None:
    """D-035, step 6. The reports stay closed, so this compares hashes: of both files, of the
    numbers, and of the code that copied them. `make page-data-check` compares the values."""
    page = json.loads(page_data.PAGE_DATA.read_text(encoding="utf-8"))
    assert {str(page_data.FINAL_ANSWERS), str(page_data.FINAL_GUARDS)} <= HELD_OUT
    with hash_only():
        sources = page_data.final_sources()
    assert page["seal"] == page_data.seal(page["final"], sources), "run `make page-data`"


def test_every_test_set_path_in_the_code_is_guarded() -> None:
    paths = {golden.TEST_PATH, adversarial.TEST_CASES_PATH, adversarial.OWNER_CASES_PATH}
    assert {str(p.resolve()) for p in paths} <= HELD_OUT


@pytest.mark.parametrize(
    "load",
    [
        golden.final_questions,
        adversarial.final_cases,
        lambda: adversarial.owner_cases(expected_sha256="0" * 64),
        lambda: golden.read_jsonl(golden.TEST_PATH),
        lambda: (adversarial.ADVERSARIAL_DIR / "../adversarial/test.jsonl").read_bytes(),
    ],
    ids=["final_questions", "final_cases", "owner_cases", "read_jsonl", "read_bytes"],
)
def test_no_loader_can_open_a_test_set(held_out_guard: State, load: Callable[[], object]) -> None:
    with pytest.raises(HeldOutOpened):
        load()
    assert len(held_out_guard.attempts) == 1
    held_out_guard.attempts.clear()  # expected in THIS test; anywhere else it fails the test


def test_the_marker_does_not_help_in_ci() -> None:
    assert may_open(True, in_ci=False)
    assert not may_open(True, in_ci=True) and not may_open(False, in_ci=False)


def test_a_hidden_attempt_still_fails_the_test(pytester: pytest.Pytester) -> None:
    pytester.makeconftest("from heldout import held_out_guard  # noqa: F401")
    pytester.makepyfile(
        """
        from app.evaluation.adversarial import final_cases

        def test_code_that_hides_the_error():
            try:
                final_cases()
            except RuntimeError:
                pass

        def test_code_that_opens_nothing():
            pass
        """
    )
    result = pytester.runpytest("-p", "no:cacheprovider")
    result.stdout.fnmatch_lines(["*tried to open a held-out test set*test.jsonl*"])
    result.assert_outcomes(passed=2, errors=1)


def test_only_this_file_uses_the_hash_exception() -> None:
    users = set()
    for path in TESTS.rglob("*.py"):
        names = {n.id for n in ast.walk(ast.parse(path.read_text("utf-8")))
                 if isinstance(n, ast.Name)}  # fmt: skip
        if "hash_only" in names or "_allow" in names:
            users.add(path.name)
    assert users == {"heldout.py", "test_held_out.py"}
