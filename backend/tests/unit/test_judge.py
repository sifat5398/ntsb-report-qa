"""Judge prompts and strict parsing (D-030). FakeAnswerModel: no network."""

import json

import pytest

from app.evaluation.judge import (
    FACT_SCHEMA,
    FAITH_SCHEMA,
    ClaimToJudge,
    FactTask,
    FaithTask,
    JudgeOutputError,
    Source,
    fact_prompt,
    faith_prompt,
    parse_facts,
    parse_faith,
    run_task,
)
from app.generation.model import FakeAnswerModel

SRC = Source("[1]", "ANC21LA073", "Analysis", "Ice accumulated on the airplane during descent.")
FAITH = FaithTask(
    "A:G002:faith",
    "How did ice play a part?",
    (ClaimToJudge("Ice built up during descent.", (SRC,)),
     ClaimToJudge("The pilot was tired.", (SRC,))),
)  # fmt: skip
FACTS = FactTask("A:G002:facts", "How did ice play a part?", ("Ice built up.", "Pilot tired."),
                 "Ice built up on the airplane. [1]")  # fmt: skip


def verdicts(*rows: dict[str, object]) -> str:
    return json.dumps({"verdicts": list(rows)})


def test_faith_prompt_holds_each_claim_and_the_full_source_text() -> None:
    p = faith_prompt(FAITH)
    assert "Claim 1: Ice built up during descent." in p and "Claim 2: The pilot was tired." in p
    assert p.count(SRC.text) == 2 and 'from="ANC21LA073 | Analysis"' in p


def test_fact_prompt_numbers_the_facts_and_wraps_the_answer() -> None:
    p = fact_prompt(FACTS)
    assert "Fact 1: Ice built up." in p and "Fact 2: Pilot tired." in p
    assert "<answer>\nIce built up on the airplane. [1]\n</answer>" in p


def test_schemas_are_strict() -> None:
    for schema in (FAITH_SCHEMA, FACT_SCHEMA):
        item = schema["properties"]["verdicts"]["items"]
        assert schema["additionalProperties"] is False and item["additionalProperties"] is False
        assert set(item["required"]) == set(item["properties"])


def test_parse_faith_in_any_order() -> None:
    text = verdicts({"claim": 2, "label": "U", "reason": "no"}, {"claim": 1, "label": "S",
                                                                 "reason": "yes"})  # fmt: skip
    assert [(v.claim, v.label) for v in parse_faith(text, 2)] == [(1, "S"), (2, "U")]


@pytest.mark.parametrize(
    "text",
    [
        "not json",
        json.dumps({"other": []}),
        verdicts({"claim": 1, "label": "S", "reason": ""}),  # one missing
        verdicts({"claim": 1, "label": "S", "reason": ""}, {"claim": 1, "label": "S",
                                                            "reason": ""}),  # duplicate
        verdicts({"claim": 1, "label": "S", "reason": ""}, {"claim": 2, "label": "X",
                                                            "reason": ""}),  # bad label
        verdicts({"claim": 1, "label": "S", "reason": ""}, {"claim": 3, "label": "S",
                                                            "reason": ""}),  # wrong number
    ],
)  # fmt: skip
def test_parse_faith_refuses_anything_else(text: str) -> None:
    with pytest.raises(JudgeOutputError):
        parse_faith(text, 2)


def test_parse_facts_needs_a_boolean() -> None:
    good = verdicts({"fact": 1, "stated": True, "reason": ""}, {"fact": 2, "stated": False,
                                                                "reason": ""})  # fmt: skip
    assert [v.stated for v in parse_facts(good, 2)] == [True, False]
    bad = verdicts({"fact": 1, "stated": "yes", "reason": ""}, {"fact": 2, "stated": False,
                                                                "reason": ""})  # fmt: skip
    with pytest.raises(JudgeOutputError):
        parse_facts(bad, 2)


def test_run_task_records_a_bad_reply_as_an_error_not_a_verdict() -> None:
    model = FakeAnswerModel("oops")
    row = run_task(model, FAITH)
    assert row["error"].startswith("the reply is not JSON") and "verdicts" not in row
    good = FakeAnswerModel(verdicts({"fact": 1, "stated": True, "reason": "r"},
                                    {"fact": 2, "stated": False, "reason": "r"}))  # fmt: skip
    row = run_task(good, FACTS)
    assert row["kind"] == "facts" and [v["stated"] for v in row["verdicts"]] == [True, False]
    assert len(good.calls) == 1
