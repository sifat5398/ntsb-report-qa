"""Seeded, stratified choice of ~25 reports (D-026). Pure functions, no network, no files.

How a run works (scripts/select_reports.py and scripts/download_reports.py):
1. `select()` walks the candidates in the seeded order. A candidate whose PDF
   is not on disk yet is counted as a tentative pick in the group its event
   year suggests, and listed in `Plan.to_download`.
2. The downloader fetches those PDFs. Their facts (pages, era, Probable Cause,
   aircraft count) are then known.
3. `select()` runs again with the new facts. Rejected PDFs free their slots,
   and the walk picks the next candidates in the same order. It stops needing
   downloads when every slot is filled by a checked PDF.
Same exports + same seed + same PDFs = the same corpus, every time.
"""

from __future__ import annotations

import random
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date

from app.corpus.carol import Candidate
from app.corpus.facts import Era, PdfFacts

SEED = 20261207  # fixed on 2026-12-07 before any result was seen; must NEVER change (D-026)
FIRST_YEAR, LAST_YEAR = 2008, 2025
# The first guess only; the era is measured from the text. Measured on 30 PDFs (2026-12-08):
# from 2012 on every report is new template (18 of 18); 2008-2011 is mixed (4 old, 5 new).
OLD_ERA_LAST_YEAR = 2011
MAX_PAGES = 25
MAX_PER_YEAR = 3
MIN_TWO_AIRCRAFT = 3
Group = tuple[Era, bool]  # (era, fatal)
# Owner's decision 2026-12-08 (D-028), made after seeing the measured eras: old-format reports
# are rare (none from 2012 on) and the 3-per-year limit leaves 12 slots for 2008-2011.
# Was old 5 + 5, new 8 + 7.
TARGETS: dict[Group, int] = {
    ("old_caps", True): 3,
    ("old_caps", False): 2,
    ("new_template", True): 10,
    ("new_template", False): 10,
}
# What we know about a candidate after the download step: its facts, or why it failed.
Known = Mapping[str, PdfFacts | str]


def group_name(group: Group) -> str:
    return f"{group[0]}/{'fatal' if group[1] else 'non-fatal'}"


def guessed_era(year: int) -> Era:
    return "old_caps" if year <= OLD_ERA_LAST_YEAR else "new_template"


@dataclass(frozen=True, slots=True)
class Sample:
    """A report already in data/raw/samples (already embedded). Always kept."""

    accident_number: str
    event_date: date
    fatal: bool
    facts: PdfFacts


@dataclass(frozen=True, slots=True)
class Pick:
    accident_number: str
    event_date: date
    group: Group
    rank: int  # 1-based position in the seeded order; 0 for a sample
    reason: str
    candidate: Candidate | None  # None for a sample that is not in the exports
    facts: PdfFacts | None  # None while the PDF is not downloaded yet


@dataclass(frozen=True, slots=True)
class Reject:
    candidate: Candidate
    group: Group
    rank: int
    reason: str


@dataclass
class Plan:
    accepted: list[Pick] = field(default_factory=list)  # checked PDFs (and samples)
    pending: list[Pick] = field(default_factory=list)  # tentative, PDF not downloaded yet
    rejected: list[Reject] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)  # shortfalls, for the log

    @property
    def to_download(self) -> list[Candidate]:
        return [p.candidate for p in self.pending if p.candidate is not None]

    @property
    def done(self) -> bool:
        return not self.pending


def seeded_order(candidates: Iterable[Candidate]) -> list[Candidate]:
    """Sort by accident number, then shuffle with the fixed seed."""
    ordered = sorted(candidates, key=lambda c: c.accident_number)
    random.Random(SEED).shuffle(ordered)
    return ordered


def in_years(c: Candidate) -> bool:
    return FIRST_YEAR <= c.year <= LAST_YEAR


class _Walk:
    def __init__(self, known: Known) -> None:
        self.known = known
        self.plan = Plan()
        self.groups: Counter[Group] = Counter()
        self.years: Counter[int] = Counter()
        self.two_aircraft = 0  # accepted or pending with a two-aircraft hint

    def full(self, group: Group) -> bool:
        return self.groups[group] >= TARGETS[group]

    def take(self, pick: Pick, *, pending: bool, two: bool) -> None:
        (self.plan.pending if pending else self.plan.accepted).append(pick)
        self.groups[pick.group] += 1
        self.years[pick.event_date.year] += 1
        self.two_aircraft += two

    def reject(self, c: Candidate, group: Group, rank: int, reason: str) -> None:
        self.plan.rejected.append(Reject(c, group, rank, reason))

    def consider(self, c: Candidate, rank: int, *, two_pass: bool) -> None:
        guess: Group = (guessed_era(c.year), c.fatal)
        known = self.known.get(c.accident_number)
        year_full = self.years[c.year] >= MAX_PER_YEAR
        if known is None:  # not downloaded: a tentative pick only if it could fit
            if not year_full and not self.full(guess):
                why = "two-aircraft pass" if two_pass else "main pass"
                pick = Pick(c.accident_number, c.event_date, guess, rank, why, c, None)
                self.take(pick, pending=True, two=two_pass)
            return
        if isinstance(known, str):
            self.reject(c, guess, rank, known)
            return
        group: Group = (known.era, c.fatal)
        reason = self.problem(c, known, two_pass)
        if not reason and year_full:
            reason = f"year {c.year} already has {MAX_PER_YEAR} reports"
        if not reason and self.full(group):
            moved = "" if group == guess else f" (measured era differs from the {c.year} guess)"
            reason = f"group {group_name(group)} is full{moved}"
        if reason:
            self.reject(c, group, rank, reason)
            return
        two = known.aircraft_count >= 2
        why = (
            f"rank {rank} in the seeded order; {group_name(group)}; {known.page_count} pages; "
            f"Probable Cause found; {known.aircraft_count} aircraft"
            + ("; two-aircraft pass" if two_pass else "")
        )
        self.take(
            Pick(c.accident_number, c.event_date, group, rank, why, c, known),
            pending=False,
            two=two,
        )

    @staticmethod
    def problem(c: Candidate, facts: PdfFacts, two_pass: bool) -> str:
        header = facts.header
        if header is not None and header.accident_number != c.accident_number:
            return f"the PDF is for {header.accident_number}, not {c.accident_number}"
        if facts.page_count > MAX_PAGES:
            return f"{facts.page_count} pages > {MAX_PAGES}"
        if not facts.has_probable_cause:
            return "no Probable Cause section"
        if two_pass and facts.aircraft_count < 2:
            return "the export lists 2 aircraft but the PDF shows 1"
        return ""


def select(candidates: Sequence[Candidate], samples: Sequence[Sample], known: Known) -> Plan:
    walk = _Walk(known)
    for s in samples:  # kept as they are: already embedded, and they count toward every limit
        group: Group = (s.facts.era, s.fatal)
        pick = Pick(
            s.accident_number, s.event_date, group, 0, "sample (already embedded)", None, s.facts
        )
        walk.take(pick, pending=False, two=s.facts.aircraft_count >= 2)
    sample_numbers = {s.accident_number for s in samples}
    order = [c for c in seeded_order(candidates) if in_years(c)]
    ranked = [(i, c) for i, c in enumerate(order, 1) if c.accident_number not in sample_numbers]

    # Pass 1: two-aircraft reports are ~1.5% of the pool, so walk the export's hints first.
    seen: set[str] = set()
    for rank, c in ranked:
        if walk.two_aircraft >= MIN_TWO_AIRCRAFT:
            break
        if c.two_aircraft_hint:
            seen.add(c.accident_number)
            walk.consider(c, rank, two_pass=True)
    if walk.two_aircraft < MIN_TWO_AIRCRAFT:
        walk.plan.notes.append(
            f"only {walk.two_aircraft} two-aircraft reports (target {MIN_TWO_AIRCRAFT})"
        )
    # Pass 2: fill every group. Walk the whole order so a downloaded PDF is never left unexplained.
    for rank, c in ranked:
        if c.accident_number not in seen:
            walk.consider(c, rank, two_pass=False)
    for group, target in TARGETS.items():
        if walk.groups[group] < target:
            walk.plan.notes.append(
                f"{group_name(group)}: only {walk.groups[group]} of {target} (pool exhausted)"
            )
    return walk.plan


def pool_counts(candidates: Iterable[Candidate]) -> dict[str, int]:
    """Pool size per guessed group, plus the two-aircraft hints, for the log before downloads."""
    counts: Counter[str] = Counter()
    for c in candidates:
        if in_years(c):
            counts[group_name((guessed_era(c.year), c.fatal))] += 1
            counts["two-aircraft hint"] += c.two_aircraft_hint
    return dict(sorted(counts.items()))
