"""(c2) stage 2 keep rule (D-030b) on hand-made records: no network, no database."""

from typing import Any

import pytest

from app.evaluation.rerank_eval import CacheOnly, RerankCacheMiss, keep_rule_c2, plan_stage2
from app.generation.cache import AnswerCache, CachedAnswerModel
from app.generation.model import FakeAnswerModel

GOLD = "The engine lost total power during the initial climb after takeoff from the strip."
NOISE = "Examination found water in the fuel strainer and in both wing tanks of the airplane."
EVIDENCE = {q: [GOLD] for q in ("G001", "G002", "G003", "G071", "G078", "G092")}


def rec(qid: str, cites: bool | None, *, refused: bool = False, invalid: int = 0,
        unans_answered: bool = False) -> dict[str, Any]:  # fmt: skip
    answerable = cites is not None
    is_refused = refused or (not answerable and not unans_answered)
    reason = "invalid_citation" if refused and invalid else "model_refused"
    chunks = [] if is_refused else [GOLD if cites else NOISE]
    return {
        "id": qid, "answerable": answerable, "refused": is_refused,
        "refusal_reason": reason if is_refused else None,
        "claims": [] if is_refused else [{"text": "c", "citations": [1]}],
        "citations": [{"n": 1, "quote": c[:30], "chunk_text": c} for c in chunks],
        "citations_proposed": None if is_refused and not invalid else len(chunks) + invalid,
        "citations_invalid": invalid,
        "quote_failures": [{"problem": "not_found", "fuzzy_ratio": 0.4}] * invalid,
        "retrieval_finds": cites,
    }  # fmt: skip


def baseline() -> dict[str, list[dict[str, Any]]]:
    return {
        "old35": [rec("G001", False), rec("G002", False), rec("G003", True), rec("G047", None)],
        "new36": [rec("G071", True), rec("G078", False), rec("G092", True), rec("G103", None)],
    }


def cand(**changes: dict[str, Any]) -> list[dict[str, Any]]:
    """The baseline with the given ids replaced; "set" added as the run writes it."""
    rows = []
    for name, records in baseline().items():
        for r in records:
            rows.append({**changes.get(r["id"], r), "set": name})
    return rows


def test_kept_with_two_gains_on_old35_and_no_loss_elsewhere() -> None:
    r = keep_rule_c2(baseline(), cand(G001=rec("G001", True), G002=rec("G002", True)), EVIDENCE)
    assert r["kept"] and r["reasons"] == []
    assert r["scopes"]["old35"]["cites_gold"] == {"gained": ["G001", "G002"], "lost": [],
                                                   "net": 2}  # fmt: skip


def test_one_gain_on_old35_is_not_enough() -> None:
    r = keep_rule_c2(baseline(), cand(G001=rec("G001", True)), EVIDENCE)
    assert not r["kept"] and r["reasons"] == ["old35 cites gold evidence +1 (needs at least +2)"]


def test_a_net_loss_on_new32_rejects_but_header4_never_decides() -> None:
    two = {"G001": rec("G001", True), "G002": rec("G002", True)}
    lost = keep_rule_c2(baseline(), cand(**two, G071=rec("G071", False)), EVIDENCE)
    assert not lost["kept"] and lost["reasons"] == ["new32 cites gold evidence -1 (a loss)"]
    header = keep_rule_c2(baseline(), cand(**two, G092=rec("G092", False)), EVIDENCE)
    assert header["kept"] and header["scopes"]["header4"]["cites_gold"]["net"] == -1


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        ({"G078": rec("G078", False, refused=True)}, "new32 false_refusals rose 0 -> 1"),
        ({"G047": rec("G047", None, unans_answered=True)},
         "old35 unanswerable_answered rose 0 -> 1"),
        ({"G103": rec("G103", None, unans_answered=True)},
         "new32 unanswerable_answered rose 0 -> 1"),
    ],
)  # fmt: skip
def test_each_guard_rejects_on_its_own(change: dict[str, Any], reason: str) -> None:
    two = {"G001": rec("G001", True), "G002": rec("G002", True)}
    r = keep_rule_c2(baseline(), cand(**two, **change), EVIDENCE)
    assert not r["kept"] and reason in r["reasons"]


def test_a_single_invalid_citation_on_old35_is_named_when_it_is_the_only_reason() -> None:
    two = {"G001": rec("G001", True, invalid=1), "G002": rec("G002", True)}
    r = keep_rule_c2(baseline(), cand(**two), EVIDENCE)
    assert r["reasons"] == ["old35 invalid_citations rose 0 -> 1"]
    assert r["only_reason_one_invalid_citation_on_old35"] is True
    worse = keep_rule_c2(baseline(), cand(G001=rec("G001", True, invalid=1)), EVIDENCE)
    assert worse["only_reason_one_invalid_citation_on_old35"] is False


def test_stage2_refuses_a_rerank_model_that_could_send(tmp_path: Any) -> None:
    cache = AnswerCache(tmp_path / "r.sqlite")
    sending = CachedAnswerModel(FakeAnswerModel("{}"), cache)
    with pytest.raises(TypeError):
        plan_stage2(None, None, {}, sending, cache, sending)  # type: ignore[arg-type]


def test_cache_only_never_answers() -> None:
    with pytest.raises(RerankCacheMiss):
        CacheOnly("m").generate("s", "p", {})
