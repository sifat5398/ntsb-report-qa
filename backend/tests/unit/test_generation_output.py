"""Strict parsing of the model's JSON (layer b, D-029) and the fake answer model."""

import json
from typing import Any

import pytest

from app.generation.model import FakeAnswerModel, ModelUnavailable
from app.generation.output import ANSWER_SCHEMA, CitationRef, OutputError, parse_answer

GOOD: dict[str, Any] = {
    "answerable": True,
    "claims": [
        {
            "text": "The engine lost power.",
            "citations": [{"source": "S2", "quote": "the engine lost total power"}],
        }
    ],
}


def test_good_answer_parses() -> None:
    parsed = parse_answer(json.dumps(GOOD))
    assert parsed.answerable is True
    assert parsed.claims[0].text == "The engine lost power."
    assert parsed.claims[0].citations == (CitationRef("S2", "the engine lost total power"),)


def test_refusal_parses_and_claims_may_be_empty() -> None:
    parsed = parse_answer('{"answerable": false, "claims": []}')
    assert (parsed.answerable, parsed.claims) == (False, ())


def test_a_claim_with_no_citations_parses_the_pipeline_refuses_it() -> None:
    reply = {"answerable": True, "claims": [{"text": "x", "citations": []}]}
    assert parse_answer(json.dumps(reply)).claims[0].citations == ()


def bad(**change: Any) -> str:
    return json.dumps({**GOOD, **change})


@pytest.mark.parametrize(
    ("text", "error"),
    [
        ("not json", "not JSON"),
        ("```json\n" + json.dumps(GOOD) + "\n```", "not JSON"),  # no fence stripping
        ("[]", "expected an object"),
        ('{"answerable": true}', "keys"),
        (bad(extra=1), "keys"),
        (bad(answerable="yes"), "true or false"),
        (bad(claims={}), "expected a list"),
        (bad(claims=[{"text": "", "citations": []}]), "non-empty string"),
        (bad(claims=[{"text": "x", "citations": [{"source": "S1"}]}]), "keys"),
        (bad(claims=[{"text": "x", "citations": [{"source": "S1", "quote": 7}]}]), "string"),
        (bad(claims=[{"text": "x", "citations": "S1"}]), "expected a list"),
    ],
)
def test_wrong_shapes_are_invalid_output(text: str, error: str) -> None:
    with pytest.raises(OutputError, match=error):
        parse_answer(text)


def test_schema_requires_every_key_the_parser_requires() -> None:
    assert set(ANSWER_SCHEMA["required"]) == {"answerable", "claims"}
    claim = ANSWER_SCHEMA["properties"]["claims"]["items"]
    assert set(claim["required"]) == {"text", "citations"}
    assert set(claim["properties"]["citations"]["items"]["required"]) == {"source", "quote"}


def test_fake_model_records_calls_and_can_fail() -> None:
    fake = FakeAnswerModel(lambda system, prompt: prompt.upper())
    assert fake.generate("sys", "hi", ANSWER_SCHEMA).text == "HI"
    assert fake.calls == [("sys", "hi")]
    down = FakeAnswerModel(ModelUnavailable("down", retry_after=5))
    with pytest.raises(ModelUnavailable):
        down.generate("s", "p", ANSWER_SCHEMA)
    assert len(down.calls) == 1
