"""Retrieval metrics on hand-made rankings, and the dev-only guard (D-030). No DB, no API."""

from pathlib import Path
from uuid import uuid4

import pytest

import app.evaluation.golden as golden
from app.evaluation import retrieval_eval as rev
from app.evaluation.golden import Evidence, GoldenQuestion
from app.evaluation.retrieval_eval import (
    RUNS,
    Hit,
    bootstrap_ci,
    chars_at,
    load_dev_questions,
    measure,
    multi_scores,
    single_scores,
    summarize,
)
from app.retrieval.models import ChunkConfig
from app.retrieval.service import RetrievalResult, RetrievedChunk, Strategy

ROOT = Path(__file__).resolve().parents[3]
Q1 = "The engine lost total power during the initial climb after takeoff."
Q2 = "Examination found water in the fuel strainer and in both wing tanks."
Q3 = "The pilot was conducting a sightseeing flight with four passengers."


def hit(report: str | None, text: str, score: float = 1.0, sim: float | None = 0.5) -> Hit:
    return Hit(str(uuid4()), report, 0, text, score, sim)


def single(*evidence: Evidence, split: str = "dev", seen: bool = False) -> GoldenQuestion:
    return GoldenQuestion(
        "G001", split, "single", "Why?",  # type: ignore[arg-type]
        expected_reports=(evidence[0].report,), evidence=evidence,
        expected_facts=("x",), seen=seen, author="claude", checked_by="t",
    )  # fmt: skip


def noise(n: int) -> list[Hit]:
    return [hit("ZZZ", f"Unrelated paragraph number {i} about the weather.") for i in range(n)]


# ---------------------------------------------------------------- single


def test_single_recall_is_the_share_of_quotes_hit_and_any_is_logged() -> None:
    q = single(Evidence("AAA", Q1), Evidence("AAA", Q2))
    chunks = [*noise(3), hit("AAA", f"Analysis. {Q1} More text."), *noise(4), hit("AAA", Q2)]
    s = single_scores(q, chunks)
    assert s["quote_ranks"] == [4, 9]
    assert (s["recall@3"], s["recall@5"], s["recall@10"]) == (0.0, 0.5, 1.0)
    assert (s["any@3"], s["any@5"], s["any@10"]) == (0.0, 1.0, 1.0)
    assert s["rr"] == 0.25


def test_a_chunk_must_come_from_the_quotes_report_and_hold_half_of_it() -> None:
    q = single(Evidence("AAA", Q1))
    half = Q1[: len(Q1) // 2 + 1]
    assert single_scores(q, [hit("BBB", Q1)])["rr"] == 0.0  # right text, wrong report
    assert single_scores(q, [hit("AAA", Q1[:10])])["rr"] == 0.0  # far less than half
    assert single_scores(q, [hit("AAA", half)])["rr"] == 1.0  # at least half


def test_every_copy_of_a_repeated_passage_is_a_hit() -> None:
    q = single(Evidence("LAX08FA265", Q1))
    copy1, copy2 = hit("LAX08FA265", f"Copy one. {Q1}"), hit("LAX08FA265", f"Copy two. {Q1}")
    assert single_scores(q, [*noise(2), copy2, copy1])["quote_ranks"] == [3]
    assert single_scores(q, [*noise(6), copy1])["quote_ranks"] == [7]


def test_nothing_found_scores_zero() -> None:
    s = single_scores(single(Evidence("AAA", Q1)), noise(10))
    assert (s["recall@10"], s["any@10"], s["rr"]) == (0.0, 0.0, 0.0)


# ---------------------------------------------------------------- multi


def multi() -> GoldenQuestion:
    return GoldenQuestion(
        "G002", "dev", "multi", "Which?", expected_reports=("AAA", "BBB", "CCC"),
        evidence=(Evidence("AAA", Q1), Evidence("BBB", Q2), Evidence("CCC", Q3)),
        expected_facts=("x",), author="claude", checked_by="t",
    )  # fmt: skip


def test_multi_strict_recall_needs_the_reports_own_quote_lenient_any_chunk() -> None:
    chunks = [
        hit("AAA", Q1),  # 1: AAA found (its quote)
        hit("BBB", "A BBB chunk about something else entirely, not the quote."),  # 2: lenient
        *noise(2),
        hit("BBB", Q2),  # 5: BBB found (strict)
        *noise(5),
    ]
    s = multi_scores(multi(), chunks)
    assert s["report_ranks"] == {"AAA": 1, "BBB": 5, "CCC": None}
    assert s["report_ranks_lenient"] == {"AAA": 1, "BBB": 2, "CCC": None}
    assert s["recall@3"] == pytest.approx(1 / 3)
    assert s["recall@5"] == s["recall@10"] == pytest.approx(2 / 3)
    assert s["lenient@3"] == pytest.approx(2 / 3)


def test_a_quote_found_in_another_report_does_not_find_this_one() -> None:
    s = multi_scores(multi(), [hit("CCC", Q1), hit("AAA", Q3)])
    assert s["recall@10"] == 0.0
    assert s["lenient@10"] == pytest.approx(2 / 3)


# ---------------------------------------------------------------- summaries


def test_chars_at_k_counts_the_top_k_texts() -> None:
    chunks = [hit("A", "x" * 100), hit("A", "y" * 10), hit("A", "z"), *noise(7)]
    c = chars_at(chunks)
    assert c["chars@3"] == 111 and c["chars@10"] > c["chars@5"] > c["chars@3"]


def test_bootstrap_is_seeded_and_brackets_the_mean() -> None:
    values = [1.0, 0.0, 1.0, 1.0, 0.0, 1.0, 1.0]
    first, second = bootstrap_ci(values), bootstrap_ci(values)
    assert first == second and first is not None
    assert first[0] <= sum(values) / len(values) <= first[1]
    assert bootstrap_ci([1.0, 1.0, 1.0]) == (1.0, 1.0)
    assert bootstrap_ci([]) is None
    assert summarize([1.0, 0.0])["sum"] == 1.0


# ---------------------------------------------------------------- the 12 runs


def test_there_are_twelve_runs() -> None:
    assert len(RUNS) == 12
    assert len({r.name for r in RUNS}) == 12


def fake_result(question: str, strategy: Strategy, config: ChunkConfig) -> RetrievalResult:
    sim = {"vector": 0.9, "keyword": 0.1, "hybrid": 0.3}[strategy] + (config == "large") * 0.01
    chunk = RetrievedChunk(
        1, 0.05, uuid4(), uuid4(), "t", "AAA", config, 0, None, Q1, 1, 1, [], sim, 1, 1, 1.0
    )
    return RetrievalResult(question, strategy, config, 10, "auto", "m", [chunk], (), (), (), 0)


def test_top_cosine_comes_from_the_vector_run_of_the_same_preset() -> None:
    q = single(Evidence("AAA", Q1))
    calls: list[tuple[str, str, bool]] = []

    def search(
        text: str, strategy: Strategy, config: ChunkConfig, collapse: bool
    ) -> RetrievalResult:
        calls.append((strategy, config, collapse))
        return fake_result(text, strategy, config)

    runs = measure([q], search)
    for run in runs:
        (row,) = run["questions"]
        assert row["top_cosine"] == (0.9 if run["config"] == "small" else 0.91), run["run"]
        assert (row["top_rrf"] is not None) == (run["strategy"] == "hybrid")
    assert calls[0] == ("vector", "small", False)  # the vector run comes first


# ---------------------------------------------------------------- dev only


def test_a_test_question_is_refused() -> None:
    with pytest.raises(ValueError, match="dev only"):
        measure(
            [single(Evidence("AAA", Q1), split="test")],
            lambda *a: fake_result("q", "vector", "small"),
        )


def test_the_loader_never_opens_test_jsonl(monkeypatch: pytest.MonkeyPatch) -> None:
    real = golden.read_jsonl

    def guarded(path: Path) -> list[GoldenQuestion]:
        assert Path(path).resolve() != golden.TEST_PATH.resolve(), "test.jsonl was opened"
        return real(path)

    def refuse(*args: object, **kwargs: object) -> list[GoldenQuestion]:
        raise AssertionError("final_questions was called")

    monkeypatch.setattr(golden, "read_jsonl", guarded)
    monkeypatch.setattr(golden, "final_questions", refuse)
    questions = load_dev_questions()
    assert len(questions) == 35 and {q.split for q in questions} == {"dev"}


@pytest.mark.parametrize(
    "path",
    [
        Path(rev.__file__),
        ROOT / "scripts" / "eval_retrieval.py",
        ROOT / "scripts" / "dev_miss_analysis.py",
        ROOT / "backend" / "app" / "evaluation" / "answer_eval.py",
        ROOT / "backend" / "app" / "evaluation" / "judge.py",
        ROOT / "scripts" / "eval_answers.py",
        ROOT / "backend" / "app" / "evaluation" / "rerank_eval.py",
        ROOT / "backend" / "app" / "retrieval" / "rerank.py",
        ROOT / "scripts" / "eval_rerank.py",
    ],
    ids=[
        "module",
        "script",
        "miss_analysis",
        "answer_eval",
        "judge",
        "eval_answers",
        "rerank_eval",
        "rerank",
        "eval_rerank",
    ],  # fmt: skip
)
def test_the_code_does_not_name_the_test_split(path: Path) -> None:
    source = path.read_text(encoding="utf-8")
    for name in ("final_questions", "TEST_PATH", "test.jsonl", "TEST_SHA256"):
        assert name not in source, f"{path.name} mentions {name}"
