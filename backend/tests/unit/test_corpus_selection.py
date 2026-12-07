"""Seeded stratified selection (D-026): targets, limits, rejections and resume. No files."""

from collections import Counter
from collections.abc import Callable
from datetime import date

import pytest

from app.corpus.carol import Candidate
from app.corpus.facts import Era, PdfFacts, ReportHeader
from app.corpus.selection import (
    MAX_PER_YEAR,
    SEED,
    TARGETS,
    Known,
    Plan,
    Sample,
    guessed_era,
    pool_counts,
    seeded_order,
    select,
)


def cand(i: int, year: int, fatal: bool, two: bool = False) -> Candidate:
    number = f"TST{year % 100:02d}{'FA' if fatal else 'LA'}{i:03d}"
    return Candidate(
        number, i, date(year, 6, 1), fatal, f"Test {i}", f"https://example.invalid/{i}", two, "a"
    )


def facts(
    c: Candidate | None = None,
    *,
    era: Era | None = None,
    pages: int = 10,
    probable_cause: bool = True,
    aircraft: int = 1,
    number: str | None = None,
) -> PdfFacts:
    header = None
    if c is not None:
        header = ReportHeader(number or c.accident_number, c.event_date, c.title, c.fatal)
    return PdfFacts(
        sha256="0" * 64,
        bytes=1,
        page_count=pages,
        era=era or (guessed_era(c.year) if c else "new_template"),
        caps_share=0.0,
        has_probable_cause=probable_cause,
        aircraft_count=aircraft,
        header=header,
        first_lines=(),
    )


def make_pool(two_aircraft: int = 4) -> list[Candidate]:
    pool = [cand(i, 2008 + i % 18, fatal=i % 3 == 0) for i in range(600)]
    pool += [cand(600 + i, 2009 + i, fatal=False, two=True) for i in range(two_aircraft)]
    return pool


Download = Callable[[Candidate], PdfFacts | str]


def run_until_done(pool: list[Candidate], download: Download) -> tuple[Plan, dict[str, object]]:
    """What the two scripts do together: select, download what is pending, repeat."""
    known: dict[str, PdfFacts | str] = {}
    for _ in range(50):
        plan = select(pool, [], known)
        if plan.done:
            return plan, dict(known)
        for c in plan.to_download:
            known[c.accident_number] = download(c)
    raise AssertionError("the selection never finished")


def groups(plan: Plan) -> Counter[tuple[str, bool]]:
    return Counter(p.group for p in plan.accepted)


def test_the_seed_is_the_committed_one() -> None:
    assert SEED == 20261207  # changing it after seeing results would cherry-pick (D-026)
    assert sum(TARGETS.values()) == 25
    # Owner decision 2026-12-08 (D-028): old-format reports are rare: old 3 + 2, new 10 + 10.
    assert TARGETS == {
        ("old_caps", True): 3,
        ("old_caps", False): 2,
        ("new_template", True): 10,
        ("new_template", False): 10,
    }


@pytest.mark.parametrize(
    ("year", "era"),
    [(2008, "old_caps"), (2011, "old_caps"), (2012, "new_template"), (2013, "new_template")],
)
def test_the_era_guess_follows_the_measured_boundary(year: int, era: str) -> None:
    # Measured on the 30 PDFs on disk (2026-12-08): every report from 2012 on is new template
    # (18 of 18); 2008-2011 is mixed (4 old, 5 new), so the year is only a first guess.
    assert guessed_era(year) == era


def test_the_order_depends_only_on_the_seed_not_on_the_input_order() -> None:
    pool = make_pool()
    first = [c.accident_number for c in seeded_order(pool)]
    assert first == [c.accident_number for c in seeded_order(reversed(pool))]
    assert first != sorted(first)  # shuffled


def test_before_any_download_the_plan_fills_every_group_tentatively() -> None:
    plan = select(make_pool(), [], {})
    assert plan.accepted == [] and len(plan.pending) == 25
    assert Counter(p.group for p in plan.pending) == Counter(TARGETS)
    years = Counter(p.event_date.year for p in plan.pending)
    assert max(years.values()) <= MAX_PER_YEAR


def test_samples_are_kept_and_count_toward_the_targets() -> None:
    sample_cand = cand(900, 2023, fatal=True)
    sample = Sample(
        sample_cand.accident_number, sample_cand.event_date, True, facts(sample_cand, aircraft=2)
    )
    plan = select(make_pool(), [sample], {})
    assert plan.accepted[0].accident_number == sample.accident_number
    assert plan.accepted[0].rank == 0 and plan.accepted[0].reason.startswith("sample")
    assert len(plan.pending) == 24
    hinted = [p for p in plan.pending if p.candidate and p.candidate.two_aircraft_hint]
    assert len(hinted) == 2  # the sample is the 1st of the 3 two-aircraft reports


def test_everything_good_gives_exactly_the_targets_and_the_same_result_again() -> None:
    pool = make_pool()
    plan, known = run_until_done(pool, lambda c: facts(c, aircraft=2 if c.two_aircraft_hint else 1))
    assert groups(plan) == Counter(TARGETS)
    assert plan.rejected == [] and plan.notes == []
    again = select(pool, [], known)  # type: ignore[arg-type]
    assert again.accepted == plan.accepted  # resume / re-run: same corpus


def test_a_rejected_pdf_is_logged_and_the_next_candidate_takes_its_place() -> None:
    pool = make_pool()
    first = select(pool, [], {}).pending
    bad = next(p.candidate for p in first if p.candidate and not p.candidate.two_aircraft_hint)
    assert bad is not None

    def download(c: Candidate) -> PdfFacts | str:
        if c == bad:
            return facts(c, pages=31)
        return facts(c, aircraft=2 if c.two_aircraft_hint else 1)

    plan, _ = run_until_done(pool, download)
    assert [(r.candidate, r.reason) for r in plan.rejected] == [(bad, "31 pages > 25")]
    assert groups(plan) == Counter(TARGETS)
    kept = {p.accident_number for p in first} - {bad.accident_number}
    assert kept <= {p.accident_number for p in plan.accepted}  # earlier picks do not move


@pytest.mark.parametrize(
    ("result", "reason"),
    [
        ({"probable_cause": False}, "no Probable Cause section"),
        ({"number": "XXX99FA999"}, "the PDF is for XXX99FA999, not "),
        ("download failed: HTTP 404", "download failed: HTTP 404"),
    ],
)
def test_every_kind_of_problem_is_a_rejection_with_its_reason(
    result: dict[str, object] | str, reason: str
) -> None:
    pool = make_pool()
    target = next(p.candidate for p in select(pool, [], {}).pending if p.candidate)
    assert target is not None
    known: Known = {
        target.accident_number: result if isinstance(result, str) else facts(target, **result)  # type: ignore[arg-type]
    }
    [rejection] = select(pool, [], known).rejected
    assert rejection.candidate == target and rejection.reason.startswith(reason)


def test_a_measured_era_moves_the_report_or_rejects_it_when_that_group_is_full() -> None:
    pool = make_pool()
    # The first plain old-year non-fatal candidate in the seeded order, measured as new template.
    first = next(
        c
        for c in seeded_order(pool)
        if guessed_era(c.year) == "old_caps" and not c.fatal and not c.two_aircraft_hint
    )
    known: Known = {first.accident_number: facts(first, era="new_template")}
    [moved] = [p for p in select(pool, [], known).accepted if p.candidate == first]
    assert moved.group == ("new_template", False)  # its measured era, not the year guess

    # Fill new_template/non-fatal with checked PDFs first: then the moved report has no room.
    plan, known_all = run_until_done(
        pool, lambda c: facts(c, aircraft=2 if c.two_aircraft_hint else 1)
    )
    last = max(p.rank for p in plan.accepted)  # an earlier rank would win the slot instead
    late = next(
        c
        for rank, c in enumerate(seeded_order(pool), 1)
        if rank > last
        and guessed_era(c.year) == "old_caps"
        and not c.fatal
        and c.accident_number not in known_all
        and not c.two_aircraft_hint
    )
    known_all[late.accident_number] = facts(late, era="new_template")
    rejections = select(pool, [], known_all).rejected  # type: ignore[arg-type]
    reasons = {r.candidate.accident_number: r.reason for r in rejections}
    assert "measured era differs" in reasons[late.accident_number]


def test_a_downloaded_pdf_that_is_not_needed_is_still_explained() -> None:
    pool = make_pool()
    plan, known = run_until_done(pool, lambda c: facts(c, aircraft=2 if c.two_aircraft_hint else 1))
    extra = next(c for c in seeded_order(pool) if c.accident_number not in known and c.year != 2008)
    known[extra.accident_number] = facts(extra)
    after = select(pool, [], known)  # type: ignore[arg-type]
    assert after.accepted == plan.accepted
    [r] = after.rejected
    assert r.candidate == extra and ("is full" in r.reason or "already has" in r.reason)


def test_a_hint_the_pdf_does_not_confirm_is_rejected_and_the_next_hint_is_tried() -> None:
    pool = make_pool(two_aircraft=5)
    hinted = [c for c in seeded_order(pool) if c.two_aircraft_hint]

    def download(c: Candidate) -> PdfFacts | str:
        return facts(c, aircraft=1 if c == hinted[0] else (2 if c.two_aircraft_hint else 1))

    plan, _ = run_until_done(pool, download)
    assert [r.reason for r in plan.rejected] == ["the export lists 2 aircraft but the PDF shows 1"]
    two = [p for p in plan.accepted if p.facts and p.facts.aircraft_count >= 2]
    assert len(two) == 3 and hinted[0].accident_number not in {p.accident_number for p in two}


def test_too_few_two_aircraft_reports_is_logged_and_the_run_carries_on() -> None:
    plan, _ = run_until_done(
        make_pool(two_aircraft=1), lambda c: facts(c, aircraft=2 if c.two_aircraft_hint else 1)
    )
    assert plan.notes == ["only 1 two-aircraft reports (target 3)"]
    assert groups(plan) == Counter(TARGETS)


def test_pool_counts_per_guessed_group() -> None:
    pool = [
        cand(1, 2010, True),
        cand(2, 2010, False, two=True),
        cand(3, 2020, True),
        cand(4, 2007, True),
    ]  # 2007 is outside the years
    assert pool_counts(pool) == {
        "new_template/fatal": 1,
        "old_caps/fatal": 1,
        "old_caps/non-fatal": 1,
        "two-aircraft hint": 1,
    }
