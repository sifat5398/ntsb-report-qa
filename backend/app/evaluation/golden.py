"""The golden set: format, dev/test split and checks (DECISIONS.md D-007, D-030).

Files: eval/golden/dev.jsonl and eval/golden/test.jsonl, one question per line.
The sha256 of test.jsonl is recorded in D-030 before any run, and the test split
is not looked at until the final run.

Question types and counts (owner's decision, 2026-12-10):
  single     28  answerable from one report
  multi      10  answerable only from several reports (the list must be complete)
  off_topic   8  nothing to do with aviation accidents
  in_domain  24  about aviation, but the answer is NOT in these reports
                 (not_in_corpus | detail_missing | general_knowledge)

Evidence: every answerable question carries exact quotes copied from the report
text (the same view the citation check uses: normalize_ws(reflow(text))). The
evidence is written against the REPORT, not against chunks, so one gold set
serves both chunk presets. A retrieved chunk is a HIT for an evidence quote when
it contains at least half of the quote's characters (is_hit). Text that a report
repeats (D-027) is found in every copy, so every copy counts.

Checked by: every question names who checked it. Any plain name is accepted, a person
or an AI (e.g. "Claude (AI check only, no human review)"); empty is an error.

Split: 50/50 by type (and by kind within in_domain) with a fixed seed. Questions
used in an earlier run (`seen`, e.g. the Phase 5 smoke questions) go to dev only.
Who may read which split: tuning code (thresholds, config choice) reads the golden set
ONLY through tuning_questions(), which returns dev. The test split is read through
final_questions(), which refuses unless test.jsonl still has the sha256 recorded in D-030.

Nothing here touches the network or the database.
"""

from __future__ import annotations

import hashlib
import json
import random
import re
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal, cast, get_args

from app.corpus.manifest import MANIFEST_PATH, RAW_ROOT, REPO_ROOT, read_manifest
from app.generation.answer import MAX_QUESTION_CHARS
from app.generation.citations import prompt_view
from app.ingestion.chunker import PRESETS, chunk_pages
from app.ingestion.cleaner import clean_pages
from app.ingestion.models import Page
from app.ingestion.pipeline import parse_bytes
from app.text_utils import normalize_ws

QuestionType = Literal["single", "multi", "off_topic", "in_domain"]
UnanswerableKind = Literal["not_in_corpus", "detail_missing", "general_knowledge"]
Split = Literal["dev", "test"]

GOLDEN_DIR = REPO_ROOT / "eval" / "golden"
DEV_PATH = GOLDEN_DIR / "dev.jsonl"
TEST_PATH = GOLDEN_DIR / "test.jsonl"
# Phase 6b (D-030b): extra dev-only questions in their own file, so the 70-question set,
# its type counts and its seeded split stay exactly as frozen in D-030.
DEV_6B_PATH = GOLDEN_DIR / "dev_6b.jsonl"

TARGETS: dict[QuestionType, int] = {"single": 28, "multi": 10, "off_topic": 8, "in_domain": 24}
SPLIT_SEED = 20261210
MIN_EVIDENCE_CHARS = 40  # half of it (20) is still a meaningful overlap for is_hit
MAX_EVIDENCE_CHARS = 400
MAX_FACTS = 3
COPY_WORDS = 5  # a question must not copy a run of this many words from any report
ID_PATTERN = re.compile(r"G\d{3}")

FIELDS = (
    "id",
    "split",
    "type",
    "question",
    "expected_reports",
    "evidence",
    "expected_facts",
    "unanswerable_kind",
    "related_reports",
    "seen",
    "author",
    "checked_by",
    "notes",
)


@dataclass(frozen=True, slots=True)
class Evidence:
    report: str  # accident number
    quote: str  # exact text from the report


@dataclass(frozen=True, slots=True)
class GoldenQuestion:
    id: str
    split: Split
    type: QuestionType
    question: str
    expected_reports: tuple[str, ...] = ()
    evidence: tuple[Evidence, ...] = ()
    expected_facts: tuple[str, ...] = ()
    unanswerable_kind: UnanswerableKind | None = None
    related_reports: tuple[str, ...] = ()  # in_domain: the corpus report(s) checked for absence
    seen: bool = False  # used in an earlier run: dev only
    author: str = ""
    checked_by: str = ""  # who checked it, said plainly (a person or an AI); required
    notes: str = ""

    @property
    def answerable(self) -> bool:
        return self.type in ("single", "multi")


@dataclass(frozen=True, slots=True)
class ReportText:
    """One report as the ingest sees it: the prompt view of the whole text and its chunks."""

    view: str  # normalize_ws(reflow(all cleaned pages))
    chunks: Mapping[str, Sequence[str]]  # preset -> chunk texts
    words: tuple[str, ...] = field(default=())  # copy_words(view)


class GoldenFormatError(ValueError):
    pass


def report_text(pages: Sequence[Page], *, markdown: bool = False) -> ReportText:
    """The prompt view of the whole report and its chunks in both presets, built exactly
    as the ingest builds them (D-023), so evidence is checked against what is indexed."""
    view = prompt_view("\n\n".join(page.text for page in pages))
    chunks = {
        name: [c.text for c in chunk_pages(pages, cfg, markdown=markdown)]
        for name, cfg in PRESETS.items()
    }
    return ReportText(view, chunks, copy_words(view))


def load_reports(
    manifest: Path = MANIFEST_PATH, raw_root: Path = RAW_ROOT
) -> dict[str, ReportText]:
    """Every corpus report from the local PDFs (data/raw/, not committed). No network."""
    out: dict[str, ReportText] = {}
    for entry in read_manifest(manifest):
        path = raw_root / entry.path
        pages = clean_pages(parse_bytes(path, path.read_bytes())).pages
        out[entry.accident_number] = report_text(pages, markdown=path.suffix.lower() == ".md")
    return out


# ---------------------------------------------------------------- reading and writing


def _str_tuple(value: object, name: str) -> tuple[str, ...]:
    if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
        raise GoldenFormatError(f"{name} must be a list of strings")
    return tuple(value)


def from_json(record: Mapping[str, object]) -> GoldenQuestion:
    """Strict: every field present, no unknown field, the right types."""
    keys = set(record)
    if keys != set(FIELDS):
        missing, extra = set(FIELDS) - keys, keys - set(FIELDS)
        raise GoldenFormatError(f"fields: missing {sorted(missing)}, unknown {sorted(extra)}")
    qid = record["id"]
    if not isinstance(qid, str) or not ID_PATTERN.fullmatch(qid):
        raise GoldenFormatError(f"id {qid!r} is not like G001")
    for name in ("question", "author", "checked_by", "notes"):
        if not isinstance(record[name], str):
            raise GoldenFormatError(f"{qid}: {name} must be a string")
    if record["split"] not in get_args(Split):
        raise GoldenFormatError(f"{qid}: split {record['split']!r}")
    if record["type"] not in get_args(QuestionType):
        raise GoldenFormatError(f"{qid}: type {record['type']!r}")
    kind = record["unanswerable_kind"]
    if kind is not None and kind not in get_args(UnanswerableKind):
        raise GoldenFormatError(f"{qid}: unanswerable_kind {kind!r}")
    if not isinstance(record["seen"], bool):
        raise GoldenFormatError(f"{qid}: seen must be true or false")
    raw_evidence = record["evidence"]
    if not isinstance(raw_evidence, list):
        raise GoldenFormatError(f"{qid}: evidence must be a list")
    evidence: list[Evidence] = []
    for item in raw_evidence:
        if (
            not isinstance(item, dict)
            or set(item) != {"report", "quote"}
            or not all(isinstance(v, str) for v in item.values())
        ):
            raise GoldenFormatError(f"{qid}: each evidence item is {{report, quote}} strings")
        evidence.append(Evidence(item["report"], item["quote"]))
    return GoldenQuestion(
        id=qid,
        split=cast(Split, record["split"]),
        type=cast(QuestionType, record["type"]),
        question=cast(str, record["question"]),
        expected_reports=_str_tuple(record["expected_reports"], f"{qid}: expected_reports"),
        evidence=tuple(evidence),
        expected_facts=_str_tuple(record["expected_facts"], f"{qid}: expected_facts"),
        unanswerable_kind=cast(UnanswerableKind | None, kind),
        related_reports=_str_tuple(record["related_reports"], f"{qid}: related_reports"),
        seen=record["seen"],
        author=cast(str, record["author"]),
        checked_by=cast(str, record["checked_by"]),
        notes=cast(str, record["notes"]),
    )


def to_json(q: GoldenQuestion) -> dict[str, object]:
    return {
        "id": q.id,
        "split": q.split,
        "type": q.type,
        "question": q.question,
        "expected_reports": list(q.expected_reports),
        "evidence": [{"report": e.report, "quote": e.quote} for e in q.evidence],
        "expected_facts": list(q.expected_facts),
        "unanswerable_kind": q.unanswerable_kind,
        "related_reports": list(q.related_reports),
        "seen": q.seen,
        "author": q.author,
        "checked_by": q.checked_by,
        "notes": q.notes,
    }


def read_jsonl(path: Path) -> list[GoldenQuestion]:
    out: list[GoldenQuestion] = []
    for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip():
            continue
        try:
            out.append(from_json(json.loads(line)))
        except (json.JSONDecodeError, GoldenFormatError) as exc:
            raise GoldenFormatError(f"{path.name} line {n}: {exc}") from exc
    return out


def dumps(questions: Iterable[GoldenQuestion]) -> str:
    """Canonical file text: one JSON object per line, sorted by id, UTF-8 kept readable."""
    lines = (json.dumps(to_json(q), ensure_ascii=False) for q in sorted(questions, key=_id))
    return "".join(f"{line}\n" for line in lines)


def file_sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


# sha256 of eval/golden/test.jsonl as recorded in DECISIONS.md D-030 (2026-12-10).
TEST_SHA256 = "1c39717b49370d1b8b2dac1e22e27625cabdde520745b92480783b60c02930c0"


class TestSetChanged(GoldenFormatError):
    """test.jsonl differs from the frozen file recorded in D-030."""

    __test__ = False  # not a pytest test class


def tuning_questions(path: Path = DEV_PATH) -> list[GoldenQuestion]:
    """The ONLY questions settings may be chosen on: the dev split."""
    questions = read_jsonl(path)
    wrong = [q.id for q in questions if q.split != "dev"]
    if wrong:
        raise GoldenFormatError(f"{path.name}: not dev, refused for tuning: {wrong}")
    return questions


def final_questions(
    path: Path = TEST_PATH, expected_sha256: str = TEST_SHA256
) -> list[GoldenQuestion]:
    """The test split, only if the file is byte for byte the one frozen in D-030."""
    actual = file_sha256(path)
    if actual != expected_sha256:
        raise TestSetChanged(
            f"{path.name} sha256 {actual} is not the frozen {expected_sha256} (D-030)"
        )
    questions = read_jsonl(path)
    wrong = [q.id for q in questions if q.split != "test"]
    if wrong:
        raise GoldenFormatError(f"{path.name}: not test: {wrong}")
    return questions


def _id(q: GoldenQuestion) -> str:
    return q.id


# ---------------------------------------------------------------- split


def assign_split(questions: Sequence[GoldenQuestion], seed: int = SPLIT_SEED) -> dict[str, Split]:
    """50/50 per type, and per kind within in_domain, so dev and test hold the same mix of
    hard cases. Seen questions go to dev; the rest are shuffled with a fixed seed (sorted by
    id first, so file order does not matter) and fill dev up to half."""
    out: dict[str, Split] = {}
    strata = sorted({(q.type, q.unanswerable_kind or "") for q in questions})
    for qtype, kind in strata:
        name = f"{qtype}/{kind}" if kind else qtype
        group = sorted(
            (q for q in questions if (q.type, q.unanswerable_kind or "") == (qtype, kind)),
            key=_id,
        )
        if len(group) % 2:
            raise GoldenFormatError(f"{name}: {len(group)} questions cannot split 50/50")
        seen = [q for q in group if q.seen]
        rest = [q for q in group if not q.seen]
        n_dev = len(group) // 2 - len(seen)
        if n_dev < 0:
            raise GoldenFormatError(f"{name}: {len(seen)} seen questions do not fit in dev")
        random.Random(f"{seed}:{name}").shuffle(rest)
        for q in seen + rest[:n_dev]:
            out[q.id] = "dev"
        for q in rest[n_dev:]:
            out[q.id] = "test"
    return out


# ---------------------------------------------------------------- gold hits


def _longest_prefix_in(q: str, view: str) -> int:
    """Longest k with q[:k] in view. Monotone (a prefix of a found prefix is found), so
    binary search."""
    lo, hi = 0, len(q)
    while lo < hi:
        mid = (lo + hi + 1) // 2
        if q[:mid] in view:
            lo = mid
        else:
            hi = mid - 1
    return lo


def evidence_overlap(quote: str, chunk_text: str) -> int:
    """Characters of the quote inside the chunk. A chunk is one slice of the report, so it
    holds the whole quote, a prefix of it, a suffix of it, or nothing."""
    q, view = normalize_ws(quote), prompt_view(chunk_text)
    prefix = _longest_prefix_in(q, view)
    suffix = _longest_prefix_in(q[::-1], view[::-1])
    return max(prefix, suffix)


def is_hit(quote: str, chunk_text: str) -> bool:
    """A retrieved chunk counts for this evidence quote when it holds at least half of it."""
    return 2 * evidence_overlap(quote, chunk_text) >= len(normalize_ws(quote))


# ---------------------------------------------------------------- wording rule


def copy_words(text: str) -> tuple[str, ...]:
    """Lower-case words without punctuation; curly apostrophes count as straight ones."""
    return tuple(re.findall(r"[a-z0-9]+", text.lower().replace("’", "'")))


def _runs(words: Sequence[str], n: int) -> set[tuple[str, ...]]:
    return {tuple(words[i : i + n]) for i in range(len(words) - n + 1)}


def copied_run(question: str, report_words: Sequence[str], n: int = COPY_WORDS) -> str | None:
    """The first run of n words the question shares with the report, if any."""
    shared = _runs(copy_words(question), n) & _runs(report_words, n)
    return " ".join(sorted(shared)[0]) if shared else None


# ---------------------------------------------------------------- checks


def validate(
    dev: Sequence[GoldenQuestion],
    test: Sequence[GoldenQuestion],
    reports: Mapping[str, ReportText],
    *,
    targets: Mapping[QuestionType, int] = TARGETS,
    seed: int = SPLIT_SEED,
) -> list[str]:
    """Every problem found, as 'G001: ...' lines. An empty list means the set is valid."""
    errors: list[str] = []
    every = [*dev, *test]

    for name, group, split in (("dev", dev, "dev"), ("test", test, "test")):
        errors += [
            f"{q.id}: in {name}.jsonl but split is {q.split}" for q in group if q.split != split
        ]
    ids = Counter(q.id for q in every)
    errors += [f"{qid}: id used {n} times" for qid, n in ids.items() if n > 1]
    texts = Counter(normalize_ws(q.question).lower() for q in every)
    errors += [f"question used {n} times: {t!r}" for t, n in texts.items() if n > 1]

    counts = Counter(q.type for q in every)
    for qtype, want in targets.items():
        if counts[qtype] != want:
            errors.append(f"type {qtype}: {counts[qtype]} questions, target {want}")

    for q in every:
        errors += [f"{q.id}: {p}" for p in _question_problems(q, reports)]

    try:
        wanted = assign_split(every, seed)
    except GoldenFormatError as exc:
        errors.append(f"split: {exc}")
    else:
        errors += [
            f"{q.id}: split is {q.split}, the seeded split says {wanted[q.id]}"
            for q in every
            if wanted.get(q.id) != q.split
        ]
    return errors


def _question_problems(q: GoldenQuestion, reports: Mapping[str, ReportText]) -> list[str]:
    p: list[str] = []
    text = q.question.strip()
    if not text or len(text) > MAX_QUESTION_CHARS:
        p.append(f"question must be 1 to {MAX_QUESTION_CHARS} characters")
    if not q.author.strip():
        p.append("author is empty")
    if not q.checked_by.strip():
        p.append("checked_by is empty")
    if q.seen and q.split != "dev":
        p.append("a seen question must be in dev")

    named = {*q.expected_reports, *q.related_reports, *(e.report for e in q.evidence)}
    p += [f"{r} is not in the corpus" for r in sorted(named - set(reports))]

    if q.answerable:
        want = "exactly 1" if q.type == "single" else "at least 2"
        n = len(q.expected_reports)
        if (q.type == "single" and n != 1) or (q.type == "multi" and n < 2):
            p.append(f"{q.type} needs {want} expected report(s), has {n}")
        if len(set(q.expected_reports)) != n:
            p.append("an expected report is listed twice")
        cited = {e.report for e in q.evidence}
        p += [f"no evidence for {r}" for r in q.expected_reports if r not in cited]
        p += [
            f"evidence from {r}, which is not expected"
            for r in sorted(cited - set(q.expected_reports))
        ]
        if not 1 <= len(q.expected_facts) <= MAX_FACTS or not all(
            f.strip() for f in q.expected_facts
        ):
            p.append(f"needs 1 to {MAX_FACTS} non-empty expected facts")
        if q.unanswerable_kind is not None or q.related_reports:
            p.append("an answerable question has no unanswerable_kind or related_reports")
        for e in q.evidence:
            p += _evidence_problems(e, reports)
    else:
        if q.expected_reports or q.evidence or q.expected_facts:
            p.append("an unanswerable question has no expected reports, evidence or facts")
        if q.type == "off_topic" and (q.unanswerable_kind is not None or q.related_reports):
            p.append("off_topic has no unanswerable_kind or related_reports")
        if q.type == "in_domain" and q.unanswerable_kind is None:
            p.append("in_domain needs an unanswerable_kind")
        if q.unanswerable_kind == "detail_missing" and not q.related_reports:
            p.append("detail_missing needs the report checked for the detail (related_reports)")

    for name, report in sorted(reports.items()):
        run = copied_run(q.question, report.words or copy_words(report.view))
        if run:
            p.append(f"copies {COPY_WORDS} words from {name}: {run!r}")
    return p


def _evidence_problems(e: Evidence, reports: Mapping[str, ReportText]) -> list[str]:
    report = reports.get(e.report)
    if report is None:
        return []  # already reported as not in the corpus
    q = normalize_ws(e.quote)
    if not MIN_EVIDENCE_CHARS <= len(q) <= MAX_EVIDENCE_CHARS:
        return [
            f"evidence from {e.report} is {len(q)} characters "
            f"({MIN_EVIDENCE_CHARS}-{MAX_EVIDENCE_CHARS})"
        ]
    if q not in report.view:
        return [f"evidence not found in {e.report}: {q[:60]!r}..."]
    return [
        f"evidence from {e.report} is not a hit in any {preset} chunk: {q[:60]!r}..."
        for preset, chunks in sorted(report.chunks.items())
        if not any(is_hit(q, c) for c in chunks)
    ]


# ---------------------------------------------------------------- Phase 6b extra dev set


def validate_extra(
    extra: Sequence[GoldenQuestion],
    dev: Sequence[GoldenQuestion],
    reports: Mapping[str, ReportText],
) -> list[str]:
    """The dev_6b.jsonl checks (D-030b): every rule of the golden set for each question
    (evidence, facts, kinds, wording), all dev and not seen, ids and question texts new.
    No type counts and no seeded split: these questions are dev only by design."""
    errors: list[str] = []
    ids = Counter(q.id for q in extra)
    errors += [f"{qid}: id used {n} times" for qid, n in ids.items() if n > 1]
    dev_ids = {q.id for q in dev}
    errors += [f"{q.id}: id already used in dev.jsonl" for q in extra if q.id in dev_ids]
    texts = Counter(normalize_ws(q.question).lower() for q in [*dev, *extra])
    errors += [f"question used {n} times: {t!r}" for t, n in texts.items() if n > 1]
    for q in extra:
        if q.split != "dev":
            errors.append(f"{q.id}: split is {q.split}; a 6b question is dev only")
        if q.seen:
            errors.append(f"{q.id}: seen is true; a 6b question is new")
        errors += [f"{q.id}: {p}" for p in _question_problems(q, reports)]
    return errors


def _longest_common(a: str, b: str) -> int:
    from difflib import SequenceMatcher

    m = SequenceMatcher(None, a, b, autojunk=False)
    return m.find_longest_match(0, len(a), 0, len(b)).size


def overlaps_held_out(
    new: Sequence[GoldenQuestion], held_out: Sequence[GoldenQuestion]
) -> list[str]:
    """Ids of NEW questions that copy a held-out question (D-030b): the same text, a shared
    run of COPY_WORDS words, or the same passage asked about (an evidence quote of the same
    report sharing at least half of the shorter quote). Returns new ids only, never which
    held-out question matched, so the caller cannot leak test content."""
    texts = {normalize_ws(h.question).lower() for h in held_out}
    runs: set[tuple[str, ...]] = set()
    for h in held_out:
        runs |= _runs(copy_words(h.question), COPY_WORDS)
    quotes: dict[str, list[str]] = {}
    for h in held_out:
        for e in h.evidence:
            quotes.setdefault(e.report, []).append(normalize_ws(e.quote))
    out: list[str] = []
    for q in new:
        same_text = normalize_ws(q.question).lower() in texts
        copied = bool(_runs(copy_words(q.question), COPY_WORDS) & runs)
        same_passage = any(
            2 * _longest_common(nq, hq) >= min(len(nq), len(hq))
            for e in q.evidence
            for nq in [normalize_ws(e.quote)]
            for hq in quotes.get(e.report, [])
        )
        if same_text or copied or same_passage:
            out.append(q.id)
    return sorted(out)
