"""Answer-run metrics and the k rule (D-030) on hand-made records. No network."""

from typing import Any

import pytest

from app.evaluation import answer_metrics as am

FACTS = {"A1": 2, "A2": 3, "A3": 1, "U1": 0, "U2": 0}


def rec(
    qid: str,
    arm: str = "k10",
    *,
    answerable: bool = True,
    refused: bool = False,
    reason: str | None = None,
    seen: bool = False,
    claims: int = 1,
    proposed: int | None = 1,
    invalid: int = 0,
) -> dict[str, Any]:
    if refused and reason is None:
        reason = "model_refused"
    return {
        "id": qid, "arm": arm, "answerable": answerable, "refused": refused,
        "refusal_reason": reason if refused else None, "seen": seen,
        "claims": [] if refused else [{"text": f"c{i}", "citations": [1]} for i in range(claims)],
        "citations_proposed": proposed, "citations_invalid": invalid,
        "quote_failures": [{"problem": "not_found", "fuzzy_ratio": 0.5}] * invalid,
    }  # fmt: skip


def faith(arm: str, qid: str, *labels: str) -> dict[str, Any]:
    return {"task_id": f"{arm}:{qid}:faith", "kind": "faith",
            "verdicts": [{"claim": i, "label": x, "reason": "r"}
                         for i, x in enumerate(labels, 1)]}  # fmt: skip


def facts(arm: str, qid: str, *stated: bool) -> dict[str, Any]:
    return {"task_id": f"{arm}:{qid}:facts", "kind": "facts",
            "verdicts": [{"fact": i, "stated": s, "reason": "r"}
                         for i, s in enumerate(stated, 1)]}  # fmt: skip


RECORDS = [
    rec("A1", seen=True),
    rec("A2"),
    rec("A3", refused=True, reason="invalid_citation", proposed=2, invalid=1),
    rec("U1", answerable=False, refused=True),
    rec("U2", answerable=False),  # an unanswerable question that was answered
]
JUDGE = [
    faith("k10", "A1", "S"), facts("k10", "A1", True, False),
    faith("k10", "A2", "P"), facts("k10", "A2", True, True, True),
    faith("k10", "U2", "U"),
]  # fmt: skip


def one_arm() -> dict[str, Any]:
    out: dict[str, Any] = am.compute(RECORDS, JUDGE, FACTS, None, arms=("k10",))
    return dict(out["arms"]["k10"])


def test_refusal_accuracy_table_reasons_and_false_refusals() -> None:
    ref = one_arm()["all"]["refusals"]
    assert ref["table"] == {"answerable_answered": 2, "answerable_refused": 1,
                            "unanswerable_answered": 1, "unanswerable_refused": 1}  # fmt: skip
    assert ref["refusal_accuracy"]["sum"] == 3 and ref["refusal_accuracy"]["n"] == 5
    assert ref["by_reason"] == {"answered": 3, "invalid_citation": 1, "model_refused": 1}
    assert ref["false_refusal_rate"]["mean"] == pytest.approx(1 / 3, abs=1e-4)
    assert ref["false_refusals"] == [{"id": "A3", "reason": "invalid_citation"}]
    assert ref["unanswerable_answered_ids"] == ["U2"]


def test_citation_validity_counts_the_refused_reply_and_skips_model_refusals() -> None:
    cit = one_arm()["all"]["citations"]
    # A1, A2, U2: 1 proposed each, all valid; A3: 2 proposed, 1 invalid; U1 model_refused: skipped
    assert (cit["proposed"], cit["invalid"], cit["replies_counted"]) == (5, 1, 4)
    assert cit["validity"]["value"] == pytest.approx(0.8)
    assert cit["invalid_citation_refusals"] == 1


def test_fact_coverage_counts_a_refusal_as_zero() -> None:
    fac = one_arm()["all"]["facts"]
    assert (fac["facts_stated"], fac["facts_total"]) == (4, 6)
    # per question: A1 1/2, A2 3/3, A3 refused 0
    assert fac["coverage_mean"]["mean"] == pytest.approx((0.5 + 1 + 0) / 3, abs=1e-4)


def test_faithfulness_over_judged_claims_of_answered_results() -> None:
    fai = one_arm()["all"]["faithfulness"]
    assert fai["labels"] == {"S": 1, "P": 1, "U": 1}
    assert fai["faithfulness"]["value"] == pytest.approx(1 / 3, abs=1e-4)


def test_the_unseen_scope_drops_seen_questions() -> None:
    m = one_arm()
    assert m["all"]["refusals"]["questions"] == 5 and m["unseen"]["refusals"]["questions"] == 4
    assert m["unseen"]["facts"]["facts_total"] == 4  # A2 3 + A3 1


def test_no_claims_and_all_refused_do_not_crash() -> None:
    records = [rec("A1", refused=True), rec("A2", refused=True), rec("U1", answerable=False,
                                                                     refused=True)]  # fmt: skip
    m = am.compute(records, [], FACTS, None, arms=("k10",))["arms"]["k10"]["all"]
    assert m["faithfulness"]["faithfulness"]["value"] is None
    assert m["faithfulness"]["faithfulness"]["ci95"] is None
    assert m["facts"]["facts_stated"] == 0 and m["facts"]["coverage_mean"]["mean"] == 0
    assert m["citations"]["validity"]["value"] is None  # model refusals propose nothing counted
    assert m["refusals"]["false_refusal_rate"]["mean"] == 1.0
    answered_no_claims = [rec("A1", claims=0, proposed=0)]
    m2 = am.compute(answered_no_claims, [facts("k10", "A1", False, False)], FACTS, None,
                    arms=("k10",))["arms"]["k10"]["all"]  # fmt: skip
    assert m2["faithfulness"]["faithfulness"]["den"] == 0


def test_a_missing_fact_verdict_is_reported_not_guessed() -> None:
    fac = am.compute([rec("A1")], [], FACTS, None, arms=("k10",))["arms"]["k10"]["all"]["facts"]
    assert fac["judge_missing"] == ["A1"] and fac["facts_stated"] is None


def test_kappa_values_and_one_label_class_is_undefined() -> None:
    perfect = am.kappa_s([("S", "S"), ("U", "P"), ("S", "S"), ("P", "U")])
    assert perfect["agreement"] == 1.0 and perfect["kappa"] == 1.0
    assert perfect["exact_agreement_3way"] == 0.5
    one_class = am.kappa_s([("S", "S"), ("S", "S")])
    assert one_class["kappa"] is None and "undefined" in one_class["kappa_note"]
    mixed = am.kappa_s([("S", "S"), ("S", "U"), ("U", "U"), ("U", "S")])
    assert mixed["agreement"] == 0.5 and mixed["kappa"] == 0.0
    assert am.kappa_s([])["kappa"] is None


def arms_for(f10: int, f20: int, fr10: int = 0, fr20: int = 0, inv10: int = 0,
             inv20: int = 0) -> dict[str, Any]:  # fmt: skip
    def arm(f: int, fr: int, inv: int) -> dict[str, Any]:
        return {"all": {"facts": {"facts_stated": f},
                        "refusals": {"table": {"answerable_refused": fr}},
                        "citations": {"invalid": inv}}}  # fmt: skip

    return {"k10": arm(f10, fr10, inv10), "k20": arm(f20, fr20, inv20)}


VALID = {"n": 45, "kappa": 0.7}


@pytest.mark.parametrize(
    ("arms", "validation", "k", "why"),
    [
        (arms_for(20, 23), VALID, 20, "covers 3 more facts"),
        (arms_for(20, 22), VALID, 10, "facts +2 (needs at least +3)"),
        (arms_for(20, 20), VALID, 10, "facts +0"),
        (arms_for(20, 25, fr10=1, fr20=2), VALID, 10, "false refusals 2 > 1"),
        (arms_for(20, 25, inv10=0, inv20=1), VALID, 10, "invalid citations 1 > 0"),
        (arms_for(20, 30), {"n": 0}, 10, "no human labels"),
        (arms_for(20, 30), {"n": 45, "kappa": 0.59}, 10, "kappa 0.59 is below 0.6"),
        (arms_for(20, 30), {"n": 45, "kappa": None}, 10, "kappa undefined"),
        (arms_for(20, 30), {"n": 45, "kappa": 0.6}, 20, "covers 10 more facts"),
    ],
)
def test_the_k_rule_as_written(
    arms: dict[str, Any], validation: dict[str, Any], k: int, why: str
) -> None:
    out = am.k_rule(arms, validation)
    assert out["k"] == k and why in out["why"]


def test_compute_says_not_validated_without_labels_and_keeps_k_10() -> None:
    records = [rec("A1"), rec("A1", "k20")]
    judge = [faith("k10", "A1", "S"), facts("k10", "A1", True, False),
             faith("k20", "A1", "S"), facts("k20", "A1", True, True)]  # fmt: skip
    out = am.compute(records, judge, FACTS, None)
    assert out["faithfulness_note"] == am.NOT_VALIDATED
    assert out["k_rule"]["k"] == 10 and "no human labels" in out["k_rule"]["why"]
    text = "\n".join(am.report_lines(out))
    assert text.count(am.NOT_VALIDATED) >= 5  # in every faithfulness line and the summary
    assert "kappa undefined" in text


def test_compute_joins_human_labels_by_claim_key() -> None:
    records = [rec("A1", claims=2), rec("A2")]
    judge = [faith("k10", "A1", "S", "U"), faith("k10", "A2", "S")]
    human = {"k10:A1:c1": "S", "k10:A1:c2": "P", "k10:A2:c1": "U", "k10:Z9:c1": "S"}
    v = am.compute(records, judge, FACTS, human, arms=("k10",))["validation"]
    assert v["n"] == 3 and v["agreement"] == pytest.approx(2 / 3, abs=1e-4)
    assert v["disagreements"] == [{"claim": "k10:A2:c1", "judge": "S", "human": "U"}]


def test_ratio_ci_is_seeded_and_brackets_the_value() -> None:
    pairs = [(1.0, 1.0), (0.0, 1.0), (2.0, 3.0), (1.0, 1.0)]
    a, b = am.ratio_ci(pairs), am.ratio_ci(pairs)
    assert a == b and a["ci95"][0] <= a["value"] <= a["ci95"][1]
