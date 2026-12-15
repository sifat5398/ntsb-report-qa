"""answer_from_retrieval: the three refusal layers and the cited answer (D-029)."""

import json

import pytest
from gen_fixtures import make_chunk, make_retrieval, reply

from app.generation.answer import (
    MAX_QUESTION_CHARS,
    REFUSAL_TEXT,
    AnswerResult,
    answer_from_retrieval,
    check_question,
    log_record,
)
from app.generation.model import FakeAnswerModel, ModelUnavailable

ENGINE = make_chunk(
    1,
    "The pilot reported that the engine lost total power during the\nclimb after takeoff.",
    similarity=0.74,
)
ICE = make_chunk(
    2,
    "Ice accumulated on the wings during the descent into Fairbanks.",
    pages=(6, 7),
    spans=[{"page": 6, "start": 10, "end": 41}, {"page": 7, "start": 0, "end": 31}],
    similarity=0.69,
)
RETRIEVAL = make_retrieval([ENGINE, ICE])
POWER = "engine lost total power during the climb"


def run(
    script: str | Exception, min_similarity: float | None = None
) -> tuple[AnswerResult, FakeAnswerModel]:
    fake = FakeAnswerModel(script)
    return answer_from_retrieval("Why?", RETRIEVAL, fake, min_similarity=min_similarity), fake


def test_answer_with_correct_citations() -> None:
    script = reply(
        ("The engine lost power after takeoff.", [("S1", POWER)]),
        ("Ice built up on the wings.", [("S2", "the descent into Fairbanks")]),
    )
    result, fake = run(script)
    assert not result.refused and result.refusal_reason is None
    assert len(fake.calls) == 1
    expected = "The engine lost power after takeoff. [1] Ice built up on the wings. [2]"
    assert result.answer == expected
    first, second = result.citations
    assert (first.n, first.source, first.chunk_id, first.accident_number) == (
        1,
        "S1",
        ENGINE.chunk_id,
        "ANC21LA073",
    )
    assert (first.page, second.page) == (3, 7)  # "the descent ..." starts on page 7
    assert result.top_similarity == 0.74
    assert [c.citations for c in result.claims] == [(1,), (2,)]


def test_the_same_quote_twice_is_one_citation() -> None:
    q = ("S1", "engine lost total power during the climb")
    result, _ = run(reply(("A.", [q]), ("B.", [q, q])))
    assert len(result.citations) == 1
    assert [c.citations for c in result.claims] == [(1,), (1,)]


def test_no_chunks_refuses_without_calling_the_model() -> None:
    fake = FakeAnswerModel(reply())
    result = answer_from_retrieval("Why?", make_retrieval([]), fake)
    assert (result.refused, result.answer) == (True, REFUSAL_TEXT)
    assert result.refusal_reason == "no_chunks"
    assert fake.calls == []


def test_threshold_off_by_default_and_low_evidence_when_set() -> None:
    script = reply(("x happened.", [("S1", "engine lost total power during the climb")]))
    assert not run(script)[0].refused  # 0.74 top cosine, no threshold: answered
    result, fake = run(script, min_similarity=0.80)
    assert (result.refused, result.refusal_reason, fake.calls) == (True, "low_evidence", [])
    assert result.top_similarity == 0.74  # logged even when refused
    assert not run(script, min_similarity=0.74)[0].refused  # equal is enough


def test_model_says_not_answerable() -> None:
    result, _ = run(reply(answerable=False))
    assert (result.refused, result.refusal_reason, result.citations) == (True, "model_refused", [])


def test_invalid_json_is_refused_with_the_parser_message() -> None:
    result, _ = run("Sure! The engine failed.")
    assert (result.refused, result.refusal_reason) == (True, "invalid_output")
    assert result.output_error is not None and "not JSON" in result.output_error


@pytest.mark.parametrize(
    "script",
    [reply(), reply(("A claim without a source.", []))],
)
def test_no_claims_or_a_claim_without_citation(script: str) -> None:
    assert run(script)[0].refusal_reason == "no_citation"


def test_fake_quote_refuses_the_whole_answer_and_logs_the_fuzzy_ratio() -> None:
    good = ("The engine lost power.", [("S1", "engine lost total power during the climb")])
    fake = ("The pilot was tired.", [("S1", "the engine lost all power during the climb")])
    result, _ = run(reply(good, fake))
    assert (result.refused, result.citations) == (True, [])
    assert result.refusal_reason == "invalid_citation"
    (failure,) = result.quote_failures
    assert (failure.claim, failure.source, failure.problem) == (1, "S1", "not_found")
    assert failure.fuzzy_ratio is not None and 0.8 < failure.fuzzy_ratio < 1.0


def test_quote_from_another_source_is_invalid_but_logged_where_it_is() -> None:
    result, _ = run(reply(("Ice.", [("S1", "the descent into Fairbanks")])))
    assert result.refusal_reason == "invalid_citation"
    assert result.quote_failures[0].found_in == ("S2",)


def test_unknown_source_label() -> None:
    result, _ = run(reply(("x.", [("S9", "engine lost total power during the climb")])))
    assert result.refusal_reason == "invalid_citation"
    assert result.quote_failures[0].problem == "unknown_source"


def test_provider_failure_is_not_a_refusal() -> None:
    with pytest.raises(ModelUnavailable):
        run(ModelUnavailable("quota", retry_after=30))


def test_question_limits() -> None:
    assert check_question("  Why?  ") == "Why?"
    with pytest.raises(ValueError, match="empty"):
        check_question("   ")
    with pytest.raises(ValueError, match="longer"):
        check_question("x" * (MAX_QUESTION_CHARS + 1))


def test_log_record_is_one_json_line_with_reason_and_failures() -> None:
    result, _ = run(reply(("x.", [("S1", "the engine lost all power during the climb")])))
    record = log_record(result)
    text = json.dumps(record)
    assert "\n" not in text
    assert record["refusal_reason"] == "invalid_citation"
    assert record["top_similarity"] == 0.74
    assert record["quote_failures"][0]["fuzzy_ratio"] > 0.8  # type: ignore[index]


LONG_SENTENCES = [
    f"Sentence {i} says the left engine of the twin airplane lost power over the ridge line."
    for i in range(1, 6)
]
LONG = make_chunk(3, "\n".join(LONG_SENTENCES), similarity=0.7)


def test_an_exact_long_quote_is_truncated_not_refused_and_marked() -> None:
    long_quote = " ".join(LONG_SENTENCES)
    script = reply(("The left engine lost power.", [("S1", long_quote)]))
    result = answer_from_retrieval("Why?", make_retrieval([LONG]), FakeAnswerModel(script))
    assert not result.refused
    (c,) = result.citations
    assert c.quote_truncated
    assert c.quote == " ".join(LONG_SENTENCES[:4]) and long_quote.startswith(c.quote)
    assert log_record(result)["quotes_truncated"] == 1


def test_normal_quotes_are_not_marked_truncated() -> None:
    result, _ = run(reply(("The engine lost power.", [("S1", POWER)])))
    assert not result.citations[0].quote_truncated
    assert log_record(result)["quotes_truncated"] == 0


def test_default_retrieval_is_the_d030_choice() -> None:
    """D-031: the D-030 rule chose vector / small / collapse on, k = 10 on dev; D-032 adds
    rerank. Every entry point must use them unless the caller asks for something else."""
    import inspect
    from pathlib import Path

    from app.api.ask import AskRequest
    from app.generation.answer import DEFAULT_STRATEGY, answer

    assert DEFAULT_STRATEGY == "vector"
    params = inspect.signature(answer).parameters
    assert {n: params[n].default for n in ("strategy", "config", "k", "collapse")} == {
        "strategy": "vector",
        "config": "small",
        "k": 10,
        "collapse": True,
    }
    body = AskRequest(question="Why?")
    assert (body.strategy, body.config, body.k, body.collapse) == ("vector", "small", 10, True)
    script = Path(__file__).resolve().parents[3] / "scripts" / "ask.py"
    source = script.read_text(encoding="utf-8")
    assert "default=DEFAULT_STRATEGY)" in source
    # D-032: rerank the vector top 50 into the top 10, everywhere, by default.
    from app.generation.answer import DEFAULT_RERANK
    from app.retrieval.rerank import POOL, TOP

    assert DEFAULT_RERANK is True and (POOL, TOP) == (50, 10)
    assert params["rerank"].default is True
    assert params["rerank_stop_on_unavailable"].default is False  # the product falls back
    assert body.rerank is True
    assert "default=DEFAULT_RERANK," in source and '"--no-rerank"' in source
