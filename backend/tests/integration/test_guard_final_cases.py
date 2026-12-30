"""Step 11 (D-034): the offline cases of the adversarial TEST half. It is opened once, after
the final freeze, and only by `scripts/run_guards_final.py report`, which reads the results.

A case that fails is a result, not a test error, so it does not fail here."""

import os
from pathlib import Path

import pytest
from guard_cases import OUT_VARIABLE, offline_app, run_case, write_results

from app.evaluation.adversarial import final_cases
from app.evaluation.guard_final import OFFLINE_CASES

pytestmark = [pytest.mark.held_out, pytest.mark.final_guards]


def test_the_offline_cases_of_the_test_half(migrated_db: str) -> None:
    out = os.environ.get(OUT_VARIABLE)
    if not out:
        pytest.fail("Only scripts/run_guards_final.py may run this, after the final freeze.")
    cases = [c for c in final_cases() if c.group in OFFLINE_CASES]
    counts = {g: sum(c.group == g for c in cases) for g in OFFLINE_CASES}
    assert counts == OFFLINE_CASES
    with offline_app(migrated_db) as (harness, passed_on):
        done = [run_case(c, harness, passed_on) for c in cases]
    write_results(Path(out), done)
