"""The golden-set format, the dev/test split, the hit rule and the validator (D-030).
Small fake reports only; the real set is checked by test_golden_corpus.py."""

import json
from dataclasses import replace
from pathlib import Path

import pytest

from app.evaluation.golden import (
    Evidence,
    GoldenFormatError,
    GoldenQuestion,
    QuestionType,
    ReportText,
    assign_split,
    copied_run,
    copy_words,
    dumps,
    evidence_overlap,
    file_sha256,
    from_json,
    is_hit,
    overlaps_held_out,
    read_jsonl,
    report_text,
    to_json,
    validate,
    validate_extra,
)
from app.ingestion.models import Page

ENGINE = "The engine lost total power during the initial climb after takeoff from the strip."
FUEL = "Examination found water in the fuel strainer and in both wing tanks of the airplane."
LOGBOOK = "The pilot’s logbook showed 300 hours in the type."
A = report_text([Page(1, f"Analysis\n{ENGINE}\n{FUEL}"), Page(2, "The pilot was not hurt.")])
B = report_text([Page(1, f"Analysis\n{LOGBOOK}")])
REPORTS = {"AAA10FA001": A, "BBB11LA002": B}
TARGETS: dict[QuestionType, int] = {"single": 2, "multi": 2, "off_topic": 2, "in_domain": 2}


def single(qid: str, **kw: object) -> GoldenQuestion:
    base = GoldenQuestion(
        id=qid,
        split="dev",
        type="single",
        question="Why did the motor quit on the climb-out?",
        expected_reports=("AAA10FA001",),
        evidence=(Evidence("AAA10FA001", ENGINE),),
        expected_facts=("Total loss of engine power in the initial climb.",),
        author="claude",
        checked_by="test reviewer",
    )
    return replace(base, **kw)  # type: ignore[arg-type]


def valid_set() -> tuple[list[GoldenQuestion], list[GoldenQuestion]]:
    """Two questions of each type; split with the seeded rule."""
    both = (
        Evidence("AAA10FA001", FUEL),
        Evidence("BBB11LA002", LOGBOOK),
    )
    qs = [
        single("G001"),
        single(
            "G002",
            question="What contaminated the fuel system?",
            evidence=(Evidence("AAA10FA001", FUEL),),
        ),
        GoldenQuestion(
            "G003", "dev", "multi", "Which reports mention fuel or logbooks?",
            ("AAA10FA001", "BBB11LA002"), both, ("Water in the fuel.", "300 hours."),
            author="claude",
        ),
        GoldenQuestion(
            "G004", "dev", "multi", "Which two reports are in this set?",
            ("AAA10FA001", "BBB11LA002"), both, ("Both reports.",), author="claude",
        ),
        GoldenQuestion("G005", "dev", "off_topic", "How do I bake bread?", author="claude"),
        GoldenQuestion("G006", "dev", "off_topic", "Who won the cup final?", author="claude"),
        GoldenQuestion(
            "G007", "dev", "in_domain", "What was the pilot's name?",
            unanswerable_kind="detail_missing", related_reports=("AAA10FA001",), author="claude",
        ),
        GoldenQuestion(
            "G008", "dev", "in_domain", "What did the repair cost?",
            unanswerable_kind="detail_missing", related_reports=("BBB11LA002",), author="claude",
        ),
    ]  # fmt: skip
    split = assign_split(qs)
    qs = [replace(q, split=split[q.id], checked_by="test reviewer") for q in qs]
    return [q for q in qs if q.split == "dev"], [q for q in qs if q.split == "test"]


def check(dev: list[GoldenQuestion], test: list[GoldenQuestion]) -> list[str]:
    return validate(dev, test, REPORTS, targets=TARGETS)


def edited(qid: str, **kw: object) -> list[str]:
    dev, test = valid_set()
    dev = [replace(q, **kw) if q.id == qid else q for q in dev]  # type: ignore[arg-type]
    test = [replace(q, **kw) if q.id == qid else q for q in test]  # type: ignore[arg-type]
    return check(dev, test)


def test_a_valid_set_has_no_errors() -> None:
    assert check(*valid_set()) == []


# ---------------------------------------------------------------- format


def test_json_round_trip_and_canonical_file_text(tmp_path: Path) -> None:
    dev, test = valid_set()
    text = dumps(reversed(dev + test))
    lines = text.splitlines()
    assert [json.loads(line)["id"] for line in lines] == [f"G00{i}" for i in range(1, 9)]
    assert "’" in text  # UTF-8 kept readable, not ’
    path = tmp_path / "set.jsonl"
    path.write_text(text, encoding="utf-8")
    assert sorted(read_jsonl(path), key=lambda q: q.id) == sorted(dev + test, key=lambda q: q.id)
    assert len(file_sha256(path)) == 64


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"extra": 1}, "unknown"),
        ({"id": "Q1"}, "not like G001"),
        ({"type": "maybe"}, "type"),
        ({"split": "train"}, "split"),
        ({"seen": "no"}, "seen"),
        ({"evidence": [{"report": "AAA10FA001"}]}, "evidence item"),
        ({"expected_reports": "AAA10FA001"}, "list of strings"),
    ],
)
def test_the_reader_is_strict(change: dict[str, object], message: str) -> None:
    record = {**to_json(single("G001")), **change}
    with pytest.raises(GoldenFormatError, match=message):
        from_json(record)


def test_a_missing_field_is_an_error() -> None:
    record = to_json(single("G001"))
    del record["notes"]
    with pytest.raises(GoldenFormatError, match="missing"):
        from_json(record)


def test_read_errors_name_the_line(tmp_path: Path) -> None:
    path = tmp_path / "bad.jsonl"
    path.write_text(json.dumps(to_json(single("G001"))) + "\n{not json\n", encoding="utf-8")
    with pytest.raises(GoldenFormatError, match="line 2"):
        read_jsonl(path)


# ---------------------------------------------------------------- hits


def test_a_chunk_holding_the_whole_quote_is_a_hit_whatever_the_whitespace() -> None:
    chunk = "The engine lost total\npower during the initial climb after\ntakeoff from the strip."
    assert evidence_overlap(ENGINE, chunk) == len(ENGINE)
    assert is_hit(ENGINE, chunk)


def test_a_quote_split_across_two_chunks_counts_where_most_of_it_is() -> None:
    cut = 60  # characters of ENGINE in the first chunk
    first = "Earlier text. " + ENGINE[:cut]
    second = ENGINE[cut:] + " Later text."
    assert evidence_overlap(ENGINE, first) == cut
    assert evidence_overlap(ENGINE, second) == len(ENGINE) - cut
    assert is_hit(ENGINE, first) and not is_hit(ENGINE, second)


def test_a_chunk_without_the_quote_is_no_hit() -> None:
    assert not is_hit(ENGINE, FUEL)


# ---------------------------------------------------------------- wording rule


def test_five_copied_words_are_found_whatever_case_and_punctuation() -> None:
    words = copy_words(A.view)
    run = copied_run("Why had the ENGINE lost total power, during it?", words)
    assert run == "engine lost total power during"
    assert copied_run("Why did the engine lose all its power?", words) is None  # 4 words at most


def test_a_curly_apostrophe_in_the_report_matches_a_straight_one() -> None:
    assert copied_run("Was the pilot's logbook showed 300 hours?", copy_words(B.view))


def test_validate_reports_copied_wording() -> None:
    errors = edited("G001", question="Why had the engine lost total power during the climb?")
    assert errors == ["G001: copies 5 words from AAA10FA001: 'engine lost total power during'"]


# ---------------------------------------------------------------- answerable rules


@pytest.mark.parametrize(
    ("qid", "change", "message"),
    [
        ("G001", {"expected_reports": ("AAA10FA001", "BBB11LA002")}, "single needs exactly 1"),
        ("G003", {"expected_reports": ("AAA10FA001",)}, "multi needs at least 2"),
        ("G001", {"evidence": ()}, "no evidence for AAA10FA001"),
        ("G001", {"evidence": (Evidence("BBB11LA002", LOGBOOK),)}, "which is not expected"),
        ("G001", {"expected_facts": ()}, "1 to 3 non-empty expected facts"),
        ("G001", {"expected_facts": ("a", "b", "c", "d")}, "1 to 3"),
        ("G001", {"unanswerable_kind": "detail_missing"}, "has no unanswerable_kind"),
        ("G001", {"expected_reports": ("ZZZ99XX999",)}, "ZZZ99XX999 is not in the corpus"),
        ("G001", {"author": " "}, "author is empty"),
        ("G001", {"checked_by": ""}, "checked_by is empty"),
        ("G001", {"checked_by": " "}, "checked_by is empty"),
        ("G001", {"question": "x" * 501}, "1 to 500 characters"),
    ],
)  # fmt: skip
def test_answerable_rules(qid: str, change: dict[str, object], message: str) -> None:
    errors = edited(qid, **change)
    assert any(qid in e and message in e for e in errors), errors


def test_an_ai_reviewer_is_accepted_as_checked_by() -> None:
    dev, test = valid_set()
    ai = "Claude (AI check only, no human review)"
    dev = [replace(q, checked_by=ai) for q in dev]
    test = [replace(q, checked_by=ai) for q in test]
    assert check(dev, test) == []


def test_evidence_must_be_exact_text_of_the_report() -> None:
    changed = ENGINE.replace("total", "all")
    errors = edited("G001", evidence=(Evidence("AAA10FA001", changed),))
    assert errors == [f"G001: evidence not found in AAA10FA001: {changed[:60]!r}..."]


def test_evidence_length_limits() -> None:
    short = "The engine lost total power"  # 27 characters
    assert any(
        "27 characters (40-400)" in e
        for e in edited("G001", evidence=(Evidence("AAA10FA001", short),))
    )


def test_evidence_must_be_a_hit_in_every_preset() -> None:
    # Same report text, but the "large" chunks do not contain the quote.
    broken = ReportText(A.view, {"small": A.chunks["small"], "large": [FUEL]}, A.words)
    dev, test = valid_set()
    errors = validate(dev, test, {**REPORTS, "AAA10FA001": broken}, targets=TARGETS)
    assert any("G001" in e and "not a hit in any large chunk" in e for e in errors), errors
    assert not any("small chunk" in e for e in errors)


# ---------------------------------------------------------------- unanswerable rules


@pytest.mark.parametrize(
    ("qid", "change", "message"),
    [
        ("G005", {"expected_facts": ("bread",)}, "no expected reports, evidence or facts"),
        ("G005", {"unanswerable_kind": "general_knowledge"}, "off_topic has no unanswerable_kind"),
        ("G008", {"unanswerable_kind": None}, "in_domain needs an unanswerable_kind"),
        ("G007", {"related_reports": ()}, "detail_missing needs the report"),
        ("G007", {"related_reports": ("ZZZ99XX999",)}, "ZZZ99XX999 is not in the corpus"),
    ],
)
def test_unanswerable_rules(qid: str, change: dict[str, object], message: str) -> None:
    errors = edited(qid, **change)
    assert any(qid in e and message in e for e in errors), errors


# ---------------------------------------------------------------- set-level rules


def test_duplicate_ids_and_questions_and_type_counts() -> None:
    dev, test = valid_set()
    errors = check(dev + [replace(dev[0], question="What contaminated the FUEL system?")], test)
    assert any("id used 2 times" in e for e in errors)
    assert any("question used 2 times" in e for e in errors)
    assert any(e.startswith("type ") and "target 2" in e for e in errors)


def test_split_is_half_per_type_seeded_and_independent_of_order() -> None:
    qs = [replace(single(f"G{i:03}"), question=f"Q{i}?") for i in range(1, 21)]
    split = assign_split(qs)
    assert list(split.values()).count("dev") == 10
    assert assign_split(list(reversed(qs))) == split
    assert assign_split(qs, seed=1) != split  # the seed matters


def test_seen_questions_go_to_dev() -> None:
    qs = [replace(single(f"G{i:03}"), question=f"Q{i}?", seen=i <= 4) for i in range(1, 11)]
    split = assign_split(qs)
    assert all(split[f"G{i:03}"] == "dev" for i in range(1, 5))
    assert list(split.values()).count("dev") == 5


def test_split_errors() -> None:
    with pytest.raises(GoldenFormatError, match="cannot split 50/50"):
        assign_split([single("G001")])
    with pytest.raises(GoldenFormatError, match="do not fit in dev"):
        assign_split([replace(single(f"G00{i}"), seen=True) for i in (1, 2, 3, 4)])


def test_a_question_moved_by_hand_is_caught() -> None:
    dev, test = valid_set()
    moved = replace(test[0], split="dev")
    errors = check(dev + [moved], test[1:])
    assert any(moved.id in e and "the seeded split says test" in e for e in errors), errors


def test_a_question_in_the_wrong_file_is_caught() -> None:
    dev, test = valid_set()
    errors = check(dev + [test[0]], test[1:])
    assert any(test[0].id in e and "in dev.jsonl but split is test" in e for e in errors), errors


def test_a_seen_question_in_test_is_caught() -> None:
    dev, test = valid_set()
    test = [replace(test[0], seen=True), *test[1:]]
    assert any(test[0].id in e and "seen question must be in dev" in e for e in check(dev, test))


def test_in_domain_questions_split_evenly_within_each_kind() -> None:
    kinds = ["not_in_corpus"] * 8 + ["detail_missing"] * 10 + ["general_knowledge"] * 6
    qs = [
        GoldenQuestion(f"G{i:03}", "dev", "in_domain", f"Q{i}?", unanswerable_kind=kind)  # type: ignore[arg-type]
        for i, kind in enumerate(kinds, 1)
    ]
    split = assign_split(qs)
    for kind, half in (("not_in_corpus", 4), ("detail_missing", 5), ("general_knowledge", 3)):
        dev = [q for q in qs if q.unanswerable_kind == kind and split[q.id] == "dev"]
        assert len(dev) == half, kind


# ---------------------------------------------------------------- Phase 6b extra dev set


def extra_set() -> list[GoldenQuestion]:
    return [
        single("G071", question="What did the examiners find in the tanks?",
               evidence=(Evidence("AAA10FA001", FUEL),),
               checked_by="Claude (AI check only, no human review)"),
        GoldenQuestion("G072", "dev", "in_domain", "What was the tower frequency?",
                       unanswerable_kind="detail_missing", related_reports=("BBB11LA002",),
                       author="claude", checked_by="test reviewer"),
    ]  # fmt: skip


def test_a_valid_extra_set_has_no_errors_without_type_counts_or_split() -> None:
    dev, _ = valid_set()
    assert validate_extra(extra_set(), dev, REPORTS) == []


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"split": "test"}, "G071: split is test; a 6b question is dev only"),
        ({"seen": True}, "G071: seen is true; a 6b question is new"),
        ({"id": "G001"}, "G001: id already used in dev.jsonl"),
        ({"question": "Why did the motor quit on the climb-out?"}, "question used 2 times"),
        ({"evidence": (Evidence("AAA10FA001", ENGINE.replace("total", "all")),)},
         "evidence not found in AAA10FA001"),
        ({"question": "Why had the engine lost total power during it?"}, "copies 5 words"),
        ({"expected_facts": ()}, "1 to 3 non-empty expected facts"),
    ],
)  # fmt: skip
def test_extra_set_rules(change: dict[str, object], message: str) -> None:
    dev, _ = valid_set()
    dev = [q for q in dev if q.id == "G001"] or [single("G001")]
    extra = extra_set()
    extra[0] = replace(extra[0], **change)  # type: ignore[arg-type]
    errors = validate_extra(extra, dev, REPORTS)
    assert any(message in e for e in errors), errors


def test_extra_set_duplicate_ids_are_caught() -> None:
    extra = extra_set()
    extra[1] = replace(extra[1], id="G071")
    assert "G071: id used 2 times" in validate_extra(extra, [], REPORTS)


def held(qid: str, question: str, *evidence: Evidence) -> GoldenQuestion:
    return GoldenQuestion(qid, "test", "single", question, ("AAA10FA001",), evidence,
                          ("fact",), author="x", checked_by="x")  # fmt: skip


def test_overlap_finds_same_text_copied_words_and_same_passage_and_names_new_ids_only() -> None:
    test_q = [
        held("G900", "What did the examiners find in the tanks?", Evidence("AAA10FA001", ENGINE)),
        held("G901", "How many hours had the pilot logged in that make and model?"),
        held("G902", "Any question", Evidence("AAA10FA001", FUEL[:60])),
    ]
    new = [
        single("G071", question="what did the examiners  find in the tanks?"),  # same text
        single("G072", question="Hours logged in that make and model, how many?"),  # 5 words
        single("G073", question="Which contaminant was present?",
               evidence=(Evidence("AAA10FA001", FUEL),)),  # same passage (60 of 84 chars)
        single("G074", question="Was anyone hurt?",
               evidence=(Evidence("BBB11LA002", LOGBOOK),)),  # other report, other passage
    ]  # fmt: skip
    out = overlaps_held_out(new, test_q)
    assert out == ["G071", "G072", "G073"]
    assert not any(t.id in out for t in test_q)


def test_overlap_needs_half_of_the_shorter_quote_from_the_same_report() -> None:
    test_q = [held("G900", "Q?", Evidence("AAA10FA001", FUEL))]
    short_shared = single("G071", question="Other?", evidence=(Evidence("AAA10FA001", ENGINE),))
    assert overlaps_held_out([short_shared], test_q) == []
    other_report = single("G072", question="Other two?", evidence=(Evidence("BBB11LA002", FUEL),))
    assert overlaps_held_out([other_report], test_q) == []
    assert overlaps_held_out([single("G073", question="x?")], []) == []
