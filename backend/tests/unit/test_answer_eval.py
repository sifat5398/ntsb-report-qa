"""The dev answer run's plumbing (D-030 pre-registration): pacing, records, the cap and
the judge tasks. FakeAnswerModel and in-memory retrievals: no network, no database."""

from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from gen_fixtures import label_of, make_chunk, make_retrieval, reply

from app.evaluation import answer_eval as ae
from app.evaluation.golden import Evidence, GoldenQuestion
from app.evaluation.judge import FactTask, FaithTask
from app.generation.cache import AnswerCache, CachedAnswerModel
from app.generation.model import FakeAnswerModel, ModelUnavailable

TEXT = "The pilot reported that the airplane accumulated ice during the descent."
QUOTE = "the airplane accumulated ice during the descent"


def q(qid: str, kind: str = "single", seen: bool = False) -> GoldenQuestion:
    answerable = kind in ("single", "multi")
    return GoldenQuestion(
        qid, "dev", kind, f"Question {qid}?",  # type: ignore[arg-type]
        expected_reports=("ANC21LA073",) if answerable else (),
        evidence=(Evidence("ANC21LA073", TEXT),) if answerable else (),
        expected_facts=("Ice built up.", "During descent.") if answerable else (),
        unanswerable_kind=None if answerable else "not_in_corpus",
        related_reports=() if answerable else ("ANC21LA073",),
        seen=seen, author="claude", checked_by="t",
    )  # fmt: skip


def planned(question: GoldenQuestion, arm: str = "k10", needs: bool = True) -> ae.Planned:
    chunks = [make_chunk(1, TEXT), make_chunk(2, "Other text about the weather that day.")]
    return ae.Planned(question, arm, 10 if arm == "k10" else 20,
                      make_retrieval(chunks, question.question), needs)  # fmt: skip


def good(system: str, prompt: str) -> str:
    return reply(("Ice built up on the airplane.", [(label_of(prompt, QUOTE), QUOTE)]))


class Clock:
    def __init__(self) -> None:
        self.t = 0.0
        self.slept: list[float] = []

    def __call__(self) -> float:
        return self.t

    def sleep(self, s: float) -> None:
        self.slept.append(s)
        self.t += s


def run(items: list[ae.Planned], m: CachedAnswerModel, **kw: Any) -> list[dict[str, Any]]:
    return ae.run_answers(items, m, sleep=lambda s: None, **kw)


def model(tmp_path: Path, script: object = good) -> CachedAnswerModel:
    return CachedAnswerModel(FakeAnswerModel(script), AnswerCache(tmp_path / "a.sqlite"))  # type: ignore[arg-type]


def test_arms_and_settings_are_the_pre_registered_ones() -> None:
    assert ae.ARMS == (("k10", 10), ("k20", 20))
    assert (ae.STRATEGY, ae.CONFIG, ae.COLLAPSE, ae.PACE_S) == ("vector", "small", True, 5.0)
    assert ae.answer_cap(70) == 73 and ae.answer_cap(0) == 0


def test_new_calls_are_paced_5_s_apart_and_cached_ones_are_not(tmp_path: Path) -> None:
    clock = Clock()
    items = [planned(q("G001")), planned(q("G002"), needs=False), planned(q("G010"))]
    rows = ae.run_answers(items, model(tmp_path), clock=clock, sleep=clock.sleep)
    assert len(rows) == 3 and clock.slept == [5.0]  # only before the second NEW call


def test_a_record_holds_what_the_metrics_and_the_judge_need(tmp_path: Path) -> None:
    (row,) = run([planned(q("G002", seen=True))], model(tmp_path))
    assert (row["id"], row["arm"], row["k"], row["seen"], row["answerable"]) == (
        "G002", "k10", 10, True, True)  # fmt: skip
    assert not row["refused"] and row["claims"][0]["citations"] == [1]
    (cite,) = row["citations"]
    assert cite["quote"] == QUOTE and cite["chunk_text"] == TEXT
    assert cite["accident_number"] == "ANC21LA073" and row["quote_failures"] == []
    assert (row["citations_proposed"], row["citations_invalid"]) == (1, 0)
    assert len(row["chunks"]) == 2 and row["top_similarity"] == 0.7


def test_an_invalid_quote_is_recorded_with_the_refusal(tmp_path: Path) -> None:
    def bad(system: str, prompt: str) -> str:
        return reply(("Ice.", [(label_of(prompt, QUOTE), "words that are not in the chunk")]))

    (row,) = run([planned(q("G002"))], model(tmp_path, bad))
    assert row["refused"] and row["refusal_reason"] == "invalid_citation"
    # answer() clears the claims on this refusal; the raw reply keeps the count.
    assert row["claims"] == [] and row["raw_reply"]
    assert (row["citations_proposed"], row["citations_invalid"]) == (1, 1)


def test_a_stop_keeps_the_records_made_so_far(tmp_path: Path) -> None:
    calls: Any = iter([good, ModelUnavailable("cap")])

    def script(system: str, prompt: str) -> str:
        step: Callable[[str, str], str] | Exception = next(calls)
        if isinstance(step, Exception):
            raise step
        return step(system, prompt)

    done: list[dict[str, object]] = []
    with pytest.raises(ModelUnavailable):
        run([planned(q("G001")), planned(q("G002"))], model(tmp_path, script),
                       on_record=done.append)  # fmt: skip
    assert [r["id"] for r in done] == ["G001"]


def test_judge_tasks(tmp_path: Path) -> None:
    def refuse(system: str, prompt: str) -> str:
        return reply(answerable=False)

    answered = run(
        [planned(q("G002")), planned(q("G002"), "k20"), planned(q("G047", "in_domain"))],
        model(tmp_path),
    )
    refused = run([planned(q("G003"))], model(tmp_path / "r", refuse))
    questions = [q("G002"), q("G003"), q("G047", "in_domain")]
    tasks = ae.judge_tasks([*answered, *refused], questions)
    ids = [t.task_id for t in tasks]
    # G047 is unanswerable but was answered: faithfulness only, no facts. G003 refused: none.
    assert ids == ["k10:G002:faith", "k10:G002:facts", "k10:G047:faith",
                   "k20:G002:faith", "k20:G002:facts"]  # fmt: skip
    faith = tasks[0]
    assert isinstance(faith, FaithTask)
    (claim,) = faith.claims
    assert claim.sources[0].text == TEXT and claim.sources[0].label == "[1]"
    facts = tasks[1]
    assert isinstance(facts, FactTask) and facts.facts == ("Ice built up.", "During descent.")


def test_judge_tasks_refuse_test_questions() -> None:
    test_q = GoldenQuestion("G009", "test", "single", "Q?", author="c", checked_by="t")
    with pytest.raises(ValueError):
        ae.judge_tasks([], [test_q])
