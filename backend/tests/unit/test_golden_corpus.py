"""The committed golden set passes every check against the real corpus (D-030).
Marker `corpus`: local PDFs and the manifest only, no network; FAILS (never skips)
when they are missing."""

import pytest

from app.evaluation.golden import DEV_PATH, TARGETS, TEST_PATH, load_reports, read_jsonl, validate


@pytest.mark.corpus
@pytest.mark.held_out
def test_the_golden_set_is_valid_against_the_corpus() -> None:
    dev, test = read_jsonl(DEV_PATH), read_jsonl(TEST_PATH)
    assert len(dev) == len(test) == sum(TARGETS.values()) // 2
    assert validate(dev, test, load_reports()) == []
