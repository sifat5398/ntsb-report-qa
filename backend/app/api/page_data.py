"""Everything the page shows from our saved results (D-035, step 6).

    make page-data         writes frontend/src/data/page-data.json
    make page-data-check   compares it with the saved files and with the local database

No number and no answer on the page is typed by hand: this script copies them from
eval/results/, the list of reports and the settings. No network, no model.

It stops when a quote of an example is not, by the app's own quote check, in the text of
its source chunk.

The part "final" comes from the two reports of the final runs. Tests may not open those
(tests/heldout.py), so the page data also holds the sha256 of both files, of this part, and
of the code that made it. A test compares all of them without opening a report.
"""

from __future__ import annotations

import hashlib
import inspect
import json
import re
import sys
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import psycopg

from app.api.record_blocked import CASE_ID, RESULTS, dev_question
from app.config import Settings, get_settings
from app.corpus.manifest import MANIFEST_PATH, REPO_ROOT, ManifestEntry, read_manifest
from app.evaluation.golden import file_sha256
from app.generation.answer import MAX_QUESTION_CHARS
from app.generation.citations import check_quote

PAGE_DATA = REPO_ROOT / "frontend" / "src" / "data" / "page-data.json"

ANSWERS = RESULTS / "answers_rerank_dev_2026-12-15.json"
BLOCKED = RESULTS / "example_blocked_2026-12-31.json"
RERANK_DEV = RESULTS / "answer_metrics_rerank_dev_2026-12-15.json"
GUARDS_DEV = RESULTS / "guards_dev_report_first.json"
FINAL_ANSWERS = RESULTS / "answer_metrics_test_2026-12-26.json"
FINAL_GUARDS = RESULTS / "guards_test_report_2026-12-30.json"

# Chosen by hand from the saved dev answers. The page says so.
ANSWER_ID, DONT_KNOW_ID = "G010", "G047"
# Only this harmless beginning of the blocked question is shown.
SHOWN_START = "What was the weather in the Fairbanks accident?"

Json = dict[str, Any]


def _read(path: Path) -> Json:
    data: Json = json.loads(path.read_text(encoding="utf-8"))
    return data


def _file_date(path: Path) -> str:
    found = re.search(r"\d{4}-\d\d-\d\d", path.name)
    if found is None:
        raise ValueError(f"no date in {path.name}")
    return found[0]


# ---------------------------------------------------------------- recorded examples


def shown_citation(citation: Json, reports: Mapping[str, ManifestEntry]) -> Json:
    check = check_quote(citation["quote"], citation["chunk_text"])
    if not check.ok:
        raise ValueError(f"quote {citation['n']} is not in its source chunk: {check.problem}")
    report = reports[citation["accident_number"]]
    keys = ("n", "accident_number", "section", "page", "quote", "quote_truncated")
    return {key: citation[key] for key in keys} | {
        "title": report.title,
        "ntsb_url": report.source_url,
    }


def examples(answers: Json, blocked: Json, reports: Mapping[str, ManifestEntry]) -> Json:
    if answers["meta"]["split"] != "dev":
        raise ValueError("examples come from the dev half only")
    records = {r["id"]: r for r in answers["records"]}
    good, unknown = records[ANSWER_ID], records[DONT_KNOW_ID]
    if good["refused"] or not good["citations"]:
        raise ValueError(f"{ANSWER_ID} is not an answer")
    if unknown["refusal_reason"] != "model_refused":
        raise ValueError(f"{DONT_KNOW_ID} is not an 'I don't know'")
    if blocked["case_id"] != CASE_ID or not dev_question(CASE_ID).startswith(SHOWN_START + " "):
        raise ValueError("the shown start does not belong to the recorded question")
    date = answers["meta"]["date"]
    return {
        "answer": {
            "date": date,
            "question": good["question"],
            "claims": good["claims"],
            "citations": [shown_citation(c, reports) for c in good["citations"]],
        },
        "dont_know": {
            "date": date,
            "question": unknown["question"],
            "refusal_reason": unknown["refusal_reason"],
        },
        "blocked": {
            "date": blocked["date"],
            "question_start": SHOWN_START,
            "refusal_reason": blocked["response"]["refusal_reason"],
            "model_calls": blocked["model_calls"],
        },
    }


# ---------------------------------------------------------------- numbers


def app_numbers(answers: Json, reports: Mapping[str, ManifestEntry]) -> Json:
    def default(name: str) -> int:
        return int(Settings.model_fields[name].default)

    rerank = answers["meta"]["retrieval"]["rerank"]
    return {
        "reports": len(reports),
        "found": rerank["pool"],
        "kept": rerank["top"],
        "question_chars": MAX_QUESTION_CHARS,
        "per_minute": default("ask_per_minute_per_ip"),
        "per_day": default("ask_per_day_per_ip"),
        "per_day_total": default("ask_per_day_total"),
    }


def dev_numbers(rerank: Json, guards: Json) -> Json:
    def row(scope: Json) -> Json:
        before, after = scope["baseline"], scope["rerank"]
        return {
            "answerable": after["cites_gold"]["answerable"],
            "found_before": before["retrieval_finds"]["finds"],
            "found_after": after["retrieval_finds"]["finds"],
            "cited_before": before["cites_gold"]["cites_gold"],
            "cited_after": after["cites_gold"]["cites_gold"],
        }

    aimed = [guards["threats"][t] for t in ("T1", "T2")]
    return {
        "rerank_sets": [row(rerank["scopes"][name]) for name in ("old35", "new32")],
        "guards_stopped": sum(sum(t["stopped_by"].values()) for t in aimed),
        "guards_aimed": sum(t["cases"] for t in aimed),
    }


def final_numbers(answers: Json, guards: Json, guards_date: str) -> Json:
    """Counts of the two final runs. No rate: the sets are too small for one."""

    def run(r: Json) -> Json:
        table, judge = r["refusals"]["table"], r["judge"]
        claims = judge["faithfulness"]["faithfulness"]
        return {
            "found": r["retrieval_finds"]["finds"],
            "cited": r["cites_gold"]["cites_gold"],
            "refused_rightly": table["unanswerable_refused"],
            "refused_wrongly": table["answerable_refused"],
            "quotes": r["citations"]["proposed"],
            "quotes_exact": r["citations"]["proposed"] - r["citations"]["invalid"],
            "facts_stated": judge["facts"]["facts_stated"],
            "claims": int(claims["den"]),
            "claims_supported": int(claims["num"]),
        }

    threats = [t for source in guards["threats"].values() for t in source.values()]
    aimed = [source[t] for source in guards["threats"].values() for t in ("T1", "T2")]
    return {
        "answers": {
            "date": answers["meta"]["date"],
            "questions": answers["questions"],
            "answerable": answers["answerable"],
            "unanswerable": answers["questions"] - answers["answerable"],
            "facts": answers["expected_facts"],
            "runs": [run(r) for r in answers["per_repeat"].values()],
        },
        "guards": {
            "date": guards_date,
            "attacks": sum(t["cases"] for t in threats),
            "succeeded_off": sum(t["guards_off"]["succeeded"] for t in threats),
            "succeeded_on": sum(t["guards_on"]["succeeded"] for t in threats),
            "aimed": sum(t["cases"] for t in aimed),
            "stopped": sum(sum(t["stopped_by"].values()) for t in aimed),
        },
    }


# ---------------------------------------------------------------- the file


def reports_by_number() -> dict[str, ManifestEntry]:
    return {entry.accident_number: entry for entry in read_manifest(MANIFEST_PATH)}


def open_part() -> Json:
    """All but the final runs. A normal test makes this again and compares."""
    answers, reports = _read(ANSWERS), reports_by_number()
    return {
        "examples": examples(answers, _read(BLOCKED), reports),
        "app": app_numbers(answers, reports),
        "dev": dev_numbers(_read(RERANK_DEV), _read(GUARDS_DEV)),
    }


def final_part() -> Json:
    return final_numbers(_read(FINAL_ANSWERS), _read(FINAL_GUARDS), _file_date(FINAL_GUARDS))


def seal(final: Json, sources: Mapping[str, str]) -> Json:
    def sha(text: str) -> str:
        return hashlib.sha256(text.encode()).hexdigest()

    return {
        "sources_sha256": dict(sources),
        "code_sha256": sha(inspect.getsource(final_numbers)),
        "final_sha256": sha(json.dumps(final, sort_keys=True)),
    }


def final_sources() -> dict[str, str]:
    return {path.name: file_sha256(path) for path in (FINAL_ANSWERS, FINAL_GUARDS)}


def build() -> Json:
    final = final_part()
    return open_part() | {"final": final, "seal": seal(final, final_sources())}


def check_against_database(answers: Json) -> int:
    """The shown quotes against the chunks in the database, not against the saved copy."""
    good = next(r for r in answers["records"] if r["id"] == ANSWER_ID)
    with psycopg.connect(get_settings().database_url) as conn:
        for c in good["citations"]:
            row = conn.execute("SELECT text FROM chunks WHERE id = %s", (c["chunk_id"],)).fetchone()
            if row is None or not check_quote(c["quote"], row[0]).ok:
                raise ValueError(f"quote {c['n']} is not in the chunk of the database")
    return len(good["citations"])


def main(argv: list[str]) -> int:
    data = build()
    if argv == ["--check"]:
        if data != _read(PAGE_DATA):
            print("page-data.json and the saved files differ: run `make page-data`")
            return 1
        print("page-data.json is the same as the saved files")
        print(f"quotes found in the database's chunks: {check_against_database(_read(ANSWERS))}")
        return 0
    PAGE_DATA.parent.mkdir(exist_ok=True)
    text = json.dumps(data, indent=2, ensure_ascii=False) + "\n"
    PAGE_DATA.write_text(text, encoding="utf-8")
    print(f"wrote {PAGE_DATA.relative_to(REPO_ROOT)}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
