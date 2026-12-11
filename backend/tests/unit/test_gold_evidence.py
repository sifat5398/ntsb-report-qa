"""D-030b primary metric "answer cites gold evidence" and the unanswerable guard.
Hand-made records only: no network, no database."""

from typing import Any

from app.evaluation.answer_metrics import (
    HEADER_FIELD_IDS,
    citation_metrics,
    cites_gold,
    gold_evidence_metrics,
    refusal_metrics,
    without_header_fields,
)

QUOTE = "The engine lost total power during the initial climb after takeoff from the strip."
OTHER = "Examination found water in the fuel strainer and in both wing tanks of the airplane."


def cit(chunk_text: str) -> dict[str, Any]:
    return {"n": 1, "quote": chunk_text[:30], "chunk_text": chunk_text}


def rec(
    qid: str,
    *chunks: str,
    answerable: bool = True,
    refused: bool = False,
    reason: str | None = None,
    invalid: int = 0,
) -> dict[str, Any]:
    model_refused = refused and reason == "model_refused"
    return {
        "id": qid, "answerable": answerable, "refused": refused,
        "refusal_reason": reason if refused or reason else None,
        "claims": [] if refused else [{"text": "c", "citations": [1]}],
        "citations": [] if refused else [cit(c) for c in chunks],
        "citations_proposed": None if model_refused else len(chunks) + invalid,
        "citations_invalid": invalid,
        "quote_failures": [{"problem": "not_found", "fuzzy_ratio": 0.5}] * invalid,
    }  # fmt: skip


def test_a_chunk_holding_the_whole_quote_counts() -> None:
    assert cites_gold(rec("G071", f"Header. {QUOTE} Tail."), [QUOTE])


def test_half_of_the_quote_is_enough_and_less_is_not() -> None:
    half = QUOTE[: (len(QUOTE) + 1) // 2]
    short = QUOTE[: len(QUOTE) // 2 - 2]
    assert cites_gold(rec("G071", f"Earlier text. {half}"), [QUOTE])
    assert not cites_gold(rec("G071", f"Earlier text. {short}"), [QUOTE])


def test_a_refused_answer_scores_zero_even_with_the_right_chunk() -> None:
    r = rec("G071", QUOTE, refused=True, reason="model_refused")
    r["citations"] = [cit(QUOTE)]  # whatever is stored, a refusal shows nothing
    assert not cites_gold(r, [QUOTE])


def test_citing_only_unrelated_chunks_does_not_count() -> None:
    assert not cites_gold(rec("G071", OTHER, "The pilot was not hurt."), [QUOTE])


def test_one_gold_quote_of_a_multi_question_is_enough() -> None:
    assert cites_gold(rec("G091", "unrelated", OTHER), [QUOTE, OTHER])


def test_the_count_covers_answerable_questions_only() -> None:
    records = [
        rec("G071", QUOTE),
        rec("G072", "unrelated"),
        rec("G073", QUOTE, refused=True, reason="model_refused"),
        rec("G103", "anything", answerable=False, refused=True, reason="model_refused"),
    ]
    evidence = {"G071": [QUOTE], "G072": [QUOTE], "G073": [QUOTE]}
    m = gold_evidence_metrics(records, evidence)
    assert (m["answerable"], m["cites_gold"]) == (3, 1)
    assert m["ids"] == ["G071"] and m["not_ids"] == ["G072", "G073"]
    assert m["rate"]["mean"] == round(1 / 3, 4)


def test_header_field_questions_are_set_apart() -> None:
    assert {"G092", "G093", "G094", "G096"} == HEADER_FIELD_IDS
    kept = without_header_fields([rec(i, QUOTE) for i in ("G091", "G092", "G093", "G095")])
    assert [r["id"] for r in kept] == ["G091", "G095"]


def test_a_partial_answer_to_an_unanswerable_question_is_caught_by_the_guard() -> None:
    """D-030b (a): after dropping an invalid claim, one verified but irrelevant claim is
    left for an unanswerable question. It is not a refusal, so the guard must count it
    as an unanswerable question that got an answer; the dropped citation stays invalid."""
    partial = rec("G099", OTHER, answerable=False, refused=False, invalid=1)
    refusal = refusal_metrics([partial])
    assert refusal["table"]["unanswerable_answered"] == 1
    assert refusal["unanswerable_answered_ids"] == ["G099"]
    assert refusal["refusal_accuracy"]["mean"] == 0.0
    cites = citation_metrics([partial])
    assert (cites["proposed"], cites["invalid"]) == (2, 1)


# ---------------------------------------------------------------- 6b scopes and finds


def test_retrieval_finds_follows_the_d030_rule() -> None:
    from app.evaluation.answer_eval import retrieval_finds
    from app.evaluation.golden import Evidence, GoldenQuestion
    from app.evaluation.retrieval_eval import Hit

    def hit(rep: str, text: str) -> Hit:
        return Hit("c", rep, 0, text, 1.0, 1.0)

    q1 = GoldenQuestion("G071", "dev", "single", "q?", ("AAA",), (Evidence("AAA", QUOTE),))
    assert retrieval_finds(q1, [hit("AAA", "x"), hit("AAA", QUOTE)]) is True
    assert retrieval_finds(q1, [hit("BBB", QUOTE)]) is False  # right text, wrong report
    q2 = GoldenQuestion("G091", "dev", "multi", "q?", ("AAA", "BBB"),
                        (Evidence("AAA", QUOTE), Evidence("BBB", OTHER)))  # fmt: skip
    assert retrieval_finds(q2, [hit("AAA", QUOTE), hit("BBB", OTHER)]) is True
    assert retrieval_finds(q2, [hit("AAA", QUOTE)]) is False
    q3 = GoldenQuestion("G103", "dev", "off_topic", "q?")
    assert retrieval_finds(q3, [hit("AAA", QUOTE)]) is None
    beyond = [hit("AAA", "x")] * 10 + [hit("AAA", QUOTE)]  # rank 11
    assert retrieval_finds(q1, beyond) is False


def test_6b_scopes_set_the_header_field_ids_apart() -> None:
    from app.evaluation.answer_metrics import compute_6b

    records = []
    for qid, chunk, finds in (("G071", QUOTE, True), ("G092", QUOTE, True),
                              ("G093", "unrelated", False)):  # fmt: skip
        r = rec(qid, chunk) | {"arm": "k10", "retrieval_finds": finds}
        records.append(r)
    records.append(rec("G103", answerable=False, refused=True, reason="model_refused")
                   | {"arm": "k10", "retrieval_finds": None})  # fmt: skip
    evidence = {"G071": [QUOTE], "G092": [QUOTE], "G093": [QUOTE]}
    m = compute_6b(records, evidence, ["k10"])["arms"]["k10"]
    assert m["new36"]["cites_gold"]["cites_gold"] == 2
    assert m["new32"]["cites_gold"]["ids"] == ["G071"]
    assert m["header4"]["cites_gold"]["ids"] == ["G092"]
    assert m["header4"]["retrieval_finds"] == {
        "answerable": 2, "finds": 1, "ids": ["G092"], "not_ids": ["G093"]}  # fmt: skip
    assert m["new32"]["refusals"]["questions"] == 2  # G071 and G103
