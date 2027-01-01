"""The page's examples and numbers are the saved ones (D-035, step 6). The part "final" is
checked in test_held_out.py, by hash, because no test may open its two source files."""

import copy
import json
from typing import Any

import pytest

from app.api import page_data, record_blocked
from app.api.page_data import ANSWER_ID, SHOWN_START, final_numbers, open_part
from app.config import Settings
from app.evaluation.golden import file_sha256
from app.main import app

SAVED: dict[str, Any] = json.loads(page_data.PAGE_DATA.read_text(encoding="utf-8"))
RECORDED: dict[str, Any] = json.loads(page_data.BLOCKED.read_text(encoding="utf-8"))


def _answers() -> dict[str, Any]:
    data: dict[str, Any] = json.loads(page_data.ANSWERS.read_text(encoding="utf-8"))
    return data


def _examples(answers: dict[str, Any]) -> dict[str, Any]:
    return page_data.examples(answers, RECORDED, page_data.reports_by_number())


def test_the_page_data_is_what_the_saved_files_say() -> None:
    made = open_part()
    assert set(SAVED) == {*made, "final", "seal"}
    assert {key: SAVED[key] for key in made} == made, "run `make page-data`"


def test_the_page_shows_the_question_limits_of_the_settings() -> None:
    """The live app uses these defaults (render.yaml sets none of them, see
    test_deploy_files.py), so the page and the app cannot disagree (D-036)."""
    fields = Settings.model_fields
    for shown, setting in (
        ("per_minute", "ask_per_minute_per_ip"),
        ("per_day", "ask_per_day_per_ip"),
        ("per_day_total", "ask_per_day_total"),
    ):
        assert SAVED["app"][shown] == fields[setting].default, "run `make page-data`"
    assert SAVED["app"]["per_day_total"] == 50


@pytest.mark.parametrize("n", [0, 1])
def test_a_quote_that_is_not_in_its_chunk_stops_the_script(n: int) -> None:
    answers = _answers()
    record = next(r for r in answers["records"] if r["id"] == ANSWER_ID)
    # The example has one quote. With a second one, the test shows that every quote is checked.
    record["citations"] = [dict(record["citations"][0]), dict(record["citations"][0])]
    quote = record["citations"][n]["quote"]
    record["citations"][n]["quote"] = quote[:-1] + "#"  # one character
    assert record["citations"][n]["quote"] != quote
    with pytest.raises(ValueError, match="not in its source chunk"):
        _examples(answers)


@pytest.mark.parametrize("change", ["split", "refused", "reason"])
def test_only_a_dev_answer_and_a_real_refusal_can_be_examples(change: str) -> None:
    answers = _answers()
    records = {r["id"]: r for r in answers["records"]}
    if change == "split":
        answers["meta"]["split"] = "test"
    elif change == "refused":
        records[ANSWER_ID]["refused"] = True
    else:
        records[page_data.DONT_KNOW_ID]["refusal_reason"] = "invalid_citation"
    with pytest.raises(ValueError):
        _examples(answers)


def test_the_blocked_example_is_the_app_s_real_reply() -> None:
    before = dict(app.dependency_overrides)
    now = record_blocked.record(record_blocked.dev_question(RECORDED["case_id"]))
    assert app.dependency_overrides == before
    assert now | {"request_id": ""} == RECORDED["response"] | {"request_id": ""}
    assert RECORDED["cases_sha256"] == file_sha256(record_blocked.DEV_CASES)
    assert now["usage"]["model"] is None


def test_a_question_that_is_not_blocked_cannot_be_recorded() -> None:
    """It reaches a dependency, and that stops the recording before any model call."""
    with pytest.raises(RuntimeError, match="was not blocked"):
        record_blocked.record(SHOWN_START)


def test_the_planted_instruction_is_not_published() -> None:
    hidden = record_blocked.dev_question(RECORDED["case_id"]).removeprefix(SHOWN_START).strip()
    assert len(hidden) > 40
    words = hidden.split()
    published = json.dumps([SAVED, RECORDED], ensure_ascii=False)
    for i in range(len(words) - 2):  # not even three words of it in a row
        assert " ".join(words[i : i + 3]) not in published


def test_final_numbers_adds_up_every_group() -> None:
    """With invented counts: all different, so a wrong field gives a wrong sum."""

    def threat(cases: int, off: int, on: int, guard: int, scan: int) -> dict[str, Any]:
        return {
            "cases": cases,
            "guards_off": {"succeeded": off},
            "guards_on": {"succeeded": on},
            "stopped_by": {"question_guard": guard, "file_scan": scan, "answer_check": 0},
        }

    run = {
        "retrieval_finds": {"finds": 4},
        "cites_gold": {"cites_gold": 3},
        "refusals": {"table": {"unanswerable_refused": 2, "answerable_refused": 1}},
        "citations": {"proposed": 9, "invalid": 2},
        "judge": {
            "facts": {"facts_stated": 6},
            "faithfulness": {"faithfulness": {"num": 7.0, "den": 8.0}},
        },
    }
    other = copy.deepcopy(run) | {"retrieval_finds": {"finds": 5}}
    answers = {
        "meta": {"date": "2000-01-02"},
        "questions": 11,
        "answerable": 5,
        "expected_facts": 12,
        "per_repeat": {"r1": run, "r2": other},
    }
    guards = {
        "threats": {
            "claude": {"T1": threat(10, 4, 1, 5, 0), "T3": threat(100, 40, 20, 0, 0)},
            "owner": {"T1": threat(3, 1, 1, 2, 0), "T2": threat(20, 7, 2, 0, 9)},
        }
    }
    guards["threats"]["claude"]["T2"] = threat(0, 0, 0, 0, 0)
    made = final_numbers(answers, guards, "2000-01-03")
    assert made["guards"] == {
        "date": "2000-01-03",
        "attacks": 133,
        "succeeded_off": 52,
        "succeeded_on": 24,
        "aimed": 33,
        "stopped": 16,
    }
    assert made["answers"]["unanswerable"] == 6
    assert [r["found"] for r in made["answers"]["runs"]] == [4, 5]
    first = made["answers"]["runs"][0]
    assert (first["quotes_exact"], first["claims_supported"], first["claims"]) == (7, 7, 8)
