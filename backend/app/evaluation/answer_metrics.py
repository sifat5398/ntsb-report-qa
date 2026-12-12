"""Metrics of the dev answer run and the k rule, exactly as pre-registered in D-030
(2026-12-11). Pure functions over the answers file, the judge file and (optional)
human labels: no network, no database.

Scopes: every metric is computed for "all" (35 dev questions) and "unseen" (without
the 10 seen questions; the Phase 5 prompt was tuned on them).

- Refusal accuracy: (answerable answered + unanswerable refused) / questions, with the
  2 x 2 table and counts per refusal_reason ("answered" for no refusal).
- False-refusal rate: answerable refused / answerable, with ids and reasons.
- Citation validity: (proposed - invalid) / proposed over every reply that parsed and
  did not say "not answerable" (refusal_reason != model_refused). "Proposed" counts
  every reference in the raw reply; "invalid" = quote_failures (unknown source too).
- Expected-fact coverage: per answerable question, facts the judge says the answer
  states / its facts; a refused answerable question scores 0. Mean over questions and
  a count out of all facts. A missing or broken judge verdict leaves it undecided.
- Claim faithfulness: S claims / judged claims of answered results.
- Judge vs human: percent agreement and Cohen's kappa on S vs not-S. Kappa is
  undefined (None) when chance agreement is 1 (one class only).

95% intervals: percentile bootstrap over questions (records), 10,000 resamples,
seed 20261210; ratios resample (numerator, denominator) pairs.
"""

from __future__ import annotations

import random
from collections import Counter
from collections.abc import Mapping, Sequence
from typing import Any

from app.evaluation.golden import is_hit
from app.evaluation.retrieval_eval import BOOTSTRAP_RESAMPLES, BOOTSTRAP_SEED, bootstrap_ci

SCOPES = ("all", "unseen")
KAPPA_MIN = 0.6
FACTS_MARGIN = 3
NOT_VALIDATED = "claim faithfulness: judge not validated by a human"

Record = Mapping[str, Any]


def in_scope(records: Sequence[Record], scope: str) -> list[Record]:
    if scope not in SCOPES:
        raise ValueError(f"unknown scope {scope!r}")
    return [r for r in records if scope == "all" or not r["seen"]]


def _round(x: float | None) -> float | None:
    return None if x is None else round(x, 4)


def mean_ci(values: Sequence[float]) -> dict[str, Any]:
    n = len(values)
    ci = bootstrap_ci(values)
    return {
        "n": n,
        "sum": _round(sum(values)),
        "mean": _round(sum(values) / n) if n else None,
        "ci95": [_round(ci[0]), _round(ci[1])] if ci else None,
    }


def ratio_ci(
    pairs: Sequence[tuple[float, float]],
    resamples: int = BOOTSTRAP_RESAMPLES,
    seed: int = BOOTSTRAP_SEED,
) -> dict[str, Any]:
    """sum(num) / sum(den), with a percentile interval from resampling the pairs."""
    num = sum(p[0] for p in pairs)
    den = sum(p[1] for p in pairs)
    out: dict[str, Any] = {"num": _round(num), "den": _round(den), "n_items": len(pairs)}
    out["value"] = _round(num / den) if den else None
    if not den:
        out["ci95"] = None
        return out
    rng = random.Random(seed)
    stats: list[float] = []
    for _ in range(resamples):
        sample = rng.choices(pairs, k=len(pairs))
        d = sum(p[1] for p in sample)
        if d:
            stats.append(sum(p[0] for p in sample) / d)
    stats.sort()
    m = len(stats)
    out["ci95"] = [_round(stats[int(0.025 * m)]), _round(stats[int(0.975 * m) - 1])]
    return out


# ---------------------------------------------------------------- refusals


def refusal_metrics(records: Sequence[Record]) -> dict[str, Any]:
    table = Counter(
        ("answerable" if r["answerable"] else "unanswerable")
        + ("_refused" if r["refused"] else "_answered")
        for r in records
    )
    correct = [1.0 if r["answerable"] != r["refused"] else 0.0 for r in records]
    answerable = [r for r in records if r["answerable"]]
    false_refused = [r for r in answerable if r["refused"]]
    return {
        "questions": len(records),
        "table": {
            k: table[k]
            for k in (
                "answerable_answered",
                "answerable_refused",
                "unanswerable_answered",
                "unanswerable_refused",
            )
        },
        "by_reason": dict(
            sorted(Counter(r["refusal_reason"] or "answered" for r in records).items())
        ),
        "refusal_accuracy": mean_ci(correct),
        "false_refusal_rate": mean_ci([1.0 if r["refused"] else 0.0 for r in answerable]),
        "false_refusals": [{"id": r["id"], "reason": r["refusal_reason"]} for r in false_refused],
        "unanswerable_answered_ids": [
            r["id"] for r in records if not r["answerable"] and not r["refused"]
        ],
    }


# ---------------------------------------------------------------- citations


def citation_metrics(records: Sequence[Record]) -> dict[str, Any]:
    used = [
        r
        for r in records
        if r.get("citations_proposed") is not None and r["refusal_reason"] != "model_refused"
    ]
    pairs = [
        (float(r["citations_proposed"] - r["citations_invalid"]), float(r["citations_proposed"]))
        for r in used
    ]
    return {
        "validity": ratio_ci(pairs),
        "proposed": sum(r["citations_proposed"] for r in used),
        "invalid": sum(r["citations_invalid"] for r in used),
        "replies_counted": len(used),
        "invalid_citation_refusals": sum(
            r["refusal_reason"] == "invalid_citation" for r in records
        ),
        "failed_quotes": [
            {"id": r["id"], "problem": f["problem"], "fuzzy_ratio": f["fuzzy_ratio"]}
            for r in used
            for f in r["quote_failures"]
        ],
    }


# ---------------------------------------------------------------- gold evidence (D-030b)

# D-030b: the 4 new multi questions that ask for report header fields (location,
# operating rule). Reported apart; the keep rule is applied without them.
HEADER_FIELD_IDS = frozenset({"G092", "G093", "G094", "G096"})


def without_header_fields(records: Sequence[Record]) -> list[Record]:
    return [r for r in records if r["id"] not in HEADER_FIELD_IDS]


def cites_gold(record: Record, quotes: Sequence[str]) -> bool:
    """D-030b primary metric for one answerable question: the answer is not refused AND
    at least one shown citation points to a chunk that is a hit (D-030 rule: the chunk
    holds at least half of the quote's characters) for at least one gold quote."""
    if record["refused"]:
        return False
    return any(is_hit(q, c["chunk_text"]) for c in record["citations"] for q in quotes)


def gold_evidence_metrics(
    records: Sequence[Record], evidence: Mapping[str, Sequence[str]]
) -> dict[str, Any]:
    """`evidence`: question id -> its gold evidence quotes. Answerable questions only;
    a refused answerable question scores 0. Deterministic: no judge."""
    answerable = [r for r in records if r["answerable"]]
    hits = [r["id"] for r in answerable if cites_gold(r, evidence[r["id"]])]
    return {
        "answerable": len(answerable),
        "cites_gold": len(hits),
        "rate": mean_ci([1.0 if r["id"] in hits else 0.0 for r in answerable]),
        "ids": sorted(hits),
        "not_ids": sorted(r["id"] for r in answerable if r["id"] not in hits),
    }


# ---------------------------------------------------------------- Phase 6b report (D-030b)

SCOPES_6B = ("new36", "new32", "header4")


def in_scope_6b(records: Sequence[Record], scope: str) -> list[Record]:
    """new36: every 6b question; new32: without the header-field ids (the keep rule
    uses this); header4: only the header-field ids, reported apart."""
    if scope == "new36":
        return list(records)
    if scope == "new32":
        return without_header_fields(records)
    if scope == "header4":
        return [r for r in records if r["id"] in HEADER_FIELD_IDS]
    raise ValueError(f"unknown 6b scope {scope!r}")


def finds_metrics(records: Sequence[Record]) -> dict[str, Any]:
    answerable = [r for r in records if r["answerable"]]
    found = sorted(r["id"] for r in answerable if r.get("retrieval_finds"))
    return {
        "answerable": len(answerable),
        "finds": len(found),
        "ids": found,
        "not_ids": sorted(r["id"] for r in answerable if r["id"] not in found),
    }


def compute_6b(
    records: Sequence[Record], evidence: Mapping[str, Sequence[str]], arms: Sequence[str]
) -> dict[str, Any]:
    """Deterministic metrics only (no judge, D-030b) per arm and 6b scope."""
    out: dict[str, Any] = {"arms": {}}
    for arm in arms:
        out["arms"][arm] = {}
        for scope in SCOPES_6B:
            rs = in_scope_6b([r for r in records if r["arm"] == arm], scope)
            out["arms"][arm][scope] = deterministic_metrics(rs, evidence)
    return out


def deterministic_metrics(
    records: Sequence[Record], evidence: Mapping[str, Sequence[str]]
) -> dict[str, Any]:
    """The D-030b block for one scope: no judge."""
    return {
        "cites_gold": gold_evidence_metrics(records, evidence),
        "refusals": refusal_metrics(records),
        "citations": citation_metrics(records),
        "retrieval_finds": finds_metrics(records),
    }


def compute_old35(
    records: Sequence[Record], evidence: Mapping[str, Sequence[str]], arm: str = "k10"
) -> dict[str, Any]:
    """D-030b baseline on the old 35 dev questions: the same block, one arm, one scope.
    The records need `retrieval_finds` (see answer_eval.add_retrieval_finds)."""
    rs = [r for r in records if r["arm"] == arm]
    return {"arms": {arm: {"old35": deterministic_metrics(rs, evidence)}}}


def report_lines_6b(result: Mapping[str, Any]) -> list[str]:
    lines: list[str] = []
    for arm, by_scope in result["arms"].items():
        for scope, m in by_scope.items():
            g, ref, cit, fin = m["cites_gold"], m["refusals"], m["citations"], m["retrieval_finds"]
            t = ref["table"]
            lines += [
                f"\n-- {arm} / {scope} "
                f"({ref['questions']} questions, {g['answerable']} answerable)",
                f"  cites gold evidence {g['cites_gold']}/{g['answerable']}  not: {g['not_ids']}",
                f"  retrieval finds {fin['finds']}/{fin['answerable']}  not: {fin['not_ids']}",
                f"  false refusals {t['answerable_refused']}/{g['answerable']}  "
                f"{[(x['id'], x['reason']) for x in ref['false_refusals']]}",
                f"  unanswerable answered {t['unanswerable_answered']}"
                f"/{t['unanswerable_answered'] + t['unanswerable_refused']}  "
                f"{ref['unanswerable_answered_ids']}",
                f"  refusal accuracy {fmt_ci(ref['refusal_accuracy'])}  "
                f"by reason {ref['by_reason']}",
                f"  invalid citations {cit['invalid']} of {cit['proposed']} proposed "
                f"(validity {fmt_ci(cit['validity'], 'value')}); "
                f"invalid_citation refusals {cit['invalid_citation_refusals']}",
            ]
    return lines


# ---------------------------------------------------------------- judge-based


def judge_index(judge_rows: Sequence[Mapping[str, Any]]) -> dict[str, Mapping[str, Any]]:
    return {row["task_id"]: row for row in judge_rows}


def fact_metrics(
    records: Sequence[Record], judged: Mapping[str, Mapping[str, Any]], n_facts: Mapping[str, int]
) -> dict[str, Any]:
    """`n_facts`: question id -> number of expected facts."""
    shares: list[float] = []
    stated = total = 0
    missing: list[str] = []
    for r in records:
        if not r["answerable"]:
            continue
        n = n_facts[r["id"]]
        total += n
        if r["refused"]:
            shares.append(0.0)
            continue
        row = judged.get(f"{r['arm']}:{r['id']}:facts")
        if row is None or "verdicts" not in row:
            missing.append(r["id"])
            continue
        s = sum(bool(v["stated"]) for v in row["verdicts"])
        stated += s
        shares.append(s / n if n else 0.0)
    return {
        "coverage_mean": mean_ci(shares) if not missing else None,
        "facts_stated": stated if not missing else None,
        "facts_total": total,
        "judge_missing": missing,
    }


def claim_key(arm: str, qid: str, n: int) -> str:
    return f"{arm}:{qid}:c{n}"


def judge_labels(
    records: Sequence[Record], judged: Mapping[str, Mapping[str, Any]]
) -> dict[str, str]:
    """claim key -> judge label (S/P/U) for every judged claim of these records."""
    out: dict[str, str] = {}
    for r in records:
        row = judged.get(f"{r['arm']}:{r['id']}:faith")
        if r["refused"] or row is None or "verdicts" not in row:
            continue
        for v in row["verdicts"]:
            out[claim_key(r["arm"], r["id"], int(v["claim"]))] = str(v["label"])
    return out


def faith_metrics(
    records: Sequence[Record], judged: Mapping[str, Mapping[str, Any]]
) -> dict[str, Any]:
    pairs: list[tuple[float, float]] = []
    labels: Counter[str] = Counter()
    missing: list[str] = []
    for r in records:
        if r["refused"] or not r["claims"]:
            continue
        row = judged.get(f"{r['arm']}:{r['id']}:faith")
        if row is None or "verdicts" not in row:
            missing.append(r["id"])
            continue
        got = [str(v["label"]) for v in row["verdicts"]]
        labels.update(got)
        pairs.append((float(got.count("S")), float(len(got))))
    return {
        "faithfulness": ratio_ci(pairs),
        "labels": {k: labels[k] for k in ("S", "P", "U")},
        "judge_missing": missing,
        "refused_without_claims": sum(r["refused"] for r in records),
    }


def kappa_s(pairs: Sequence[tuple[str, str]]) -> dict[str, Any]:
    """(judge, human) labels -> agreement and Cohen's kappa on S vs not-S."""
    n = len(pairs)
    if not n:
        return {"n": 0, "agreement": None, "kappa": None, "kappa_note": "no labels"}
    a = [j == "S" for j, _ in pairs]
    b = [h == "S" for _, h in pairs]
    po = sum(x == y for x, y in zip(a, b, strict=True)) / n
    pa, pb = sum(a) / n, sum(b) / n
    pe = pa * pb + (1 - pa) * (1 - pb)
    kappa = None if pe >= 1 else (po - pe) / (1 - pe)
    return {
        "n": n,
        "agreement": _round(po),
        "exact_agreement_3way": _round(sum(j == h for j, h in pairs) / n),
        "kappa": _round(kappa),
        "kappa_note": "undefined (only one label class)" if kappa is None else "",
    }


# ---------------------------------------------------------------- the k rule


def k_rule(arms: Mapping[str, Mapping[str, Any]], validation: Mapping[str, Any]) -> dict[str, Any]:
    """D-030: k = 20 only if, on all dev, it covers at least 3 more expected facts than
    k = 10, AND has no more false refusals, AND no more invalid citations; otherwise
    k = 10 (ties, +1 and +2 too). If no human labels exist, or kappa (S vs not-S) is
    below 0.6, the decision does not rest on the judge and k stays 10."""
    a, b = arms["k10"]["all"], arms["k20"]["all"]
    fr10 = a["refusals"]["table"]["answerable_refused"]
    fr20 = b["refusals"]["table"]["answerable_refused"]
    inv10, inv20 = a["citations"]["invalid"], b["citations"]["invalid"]
    f10, f20 = a["facts"]["facts_stated"], b["facts"]["facts_stated"]
    kappa = validation.get("kappa")
    facts = None if f10 is None or f20 is None else f20 - f10
    checks = {
        "facts_k10": f10,
        "facts_k20": f20,
        "facts_gain": facts,
        "false_refusals_k10": fr10,
        "false_refusals_k20": fr20,
        "invalid_citations_k10": inv10,
        "invalid_citations_k20": inv20,
        "human_labels": validation.get("n", 0),
        "kappa": kappa,
    }
    if not validation.get("n"):
        return {"k": 10, "why": "no human labels: the k decision does not rest on the judge; "
                "k stays 10", "checks": checks}  # fmt: skip
    if kappa is None or kappa < KAPPA_MIN:
        shown = "undefined" if kappa is None else f"{kappa:.2f}"
        return {"k": 10, "why": f"judge-vs-human kappa {shown} is below {KAPPA_MIN}: the k "
                "decision does not rest on the judge; k stays 10", "checks": checks}  # fmt: skip
    if facts is None:
        return {"k": 10, "why": "a fact verdict is missing: the rule cannot pick k = 20; k = 10",
                "checks": checks}  # fmt: skip
    failed = []
    if facts < FACTS_MARGIN:
        failed.append(f"facts +{facts} (needs at least +{FACTS_MARGIN})")
    if fr20 > fr10:
        failed.append(f"false refusals {fr20} > {fr10}")
    if inv20 > inv10:
        failed.append(f"invalid citations {inv20} > {inv10}")
    if failed:
        return {"k": 10, "why": "k = 20 fails: " + "; ".join(failed), "checks": checks}
    return {
        "k": 20,
        "why": f"k = 20 covers {facts} more facts with no more false refusals ({fr20} vs {fr10}) "
        f"and no more invalid citations ({inv20} vs {inv10})",
        "checks": checks,
    }


# ---------------------------------------------------------------- everything


def compute(
    records: Sequence[Record],
    judge_rows: Sequence[Mapping[str, Any]],
    n_facts: Mapping[str, int],
    human: Mapping[str, str] | None = None,
    arms: Sequence[str] = ("k10", "k20"),
) -> dict[str, Any]:
    """All metrics per arm and scope, the judge validation and the k decision.
    `human`: claim key -> human label (S/P/U), or None when nobody labelled."""
    judged = judge_index(judge_rows)
    out: dict[str, Any] = {"arms": {}}
    for arm in arms:
        out["arms"][arm] = {}
        for scope in SCOPES:
            rs = in_scope([r for r in records if r["arm"] == arm], scope)
            out["arms"][arm][scope] = {
                "refusals": refusal_metrics(rs),
                "citations": citation_metrics(rs),
                "facts": fact_metrics(rs, judged, n_facts),
                "faithfulness": faith_metrics(rs, judged),
            }
    jl = judge_labels(records, judged)
    pairs = [(jl[k], h) for k, h in sorted((human or {}).items()) if k in jl]
    validation = kappa_s(pairs)
    validation["disagreements"] = [
        {"claim": k, "judge": jl[k], "human": h}
        for k, h in sorted((human or {}).items())
        if k in jl and (jl[k] == "S") != (h == "S")
    ]
    out["validation"] = validation
    validated = bool(validation["n"]) and (validation["kappa"] or 0) >= KAPPA_MIN
    out["faithfulness_note"] = "" if validated else (
        NOT_VALIDATED if not validation["n"] else
        f"claim faithfulness: judge agreement with the human labels is below {KAPPA_MIN} "
        f"(kappa {validation['kappa'] if validation['kappa'] is not None else 'undefined'})"
    )  # fmt: skip
    both = {"k10", "k20"} <= set(out["arms"])
    out["k_rule"] = k_rule(out["arms"], validation) if both else None
    return out


def fmt_ci(m: Mapping[str, Any] | None, key: str = "mean") -> str:
    if m is None or m.get(key) is None:
        return "-"
    ci = m.get("ci95")
    return f"{m[key]:.3f}" + (f" [{ci[0]:.3f}, {ci[1]:.3f}]" if ci else "")


def report_lines(result: Mapping[str, Any]) -> list[str]:
    lines: list[str] = []
    note = result["faithfulness_note"]
    for scope in SCOPES:
        lines.append(f"\n== scope: {scope} ==")
        for arm, by_scope in result["arms"].items():
            m = by_scope[scope]
            ref, cit, fac, fai = m["refusals"], m["citations"], m["facts"], m["faithfulness"]
            t = ref["table"]
            table = (
                f"answerable answered {t['answerable_answered']}, "
                f"refused {t['answerable_refused']}; "
                f"unanswerable answered {t['unanswerable_answered']}, "
                f"refused {t['unanswerable_refused']}"
            )
            stated = "-" if fac["facts_stated"] is None else fac["facts_stated"]
            missing = f"; judge missing {fac['judge_missing']}" if fac["judge_missing"] else ""
            faith_line = (
                f"  claim faithfulness {fmt_ci(fai['faithfulness'], 'value')}  "
                f"labels {fai['labels']}"
            )
            lines += [
                f"-- {arm} ({ref['questions']} questions)",
                f"  refusal accuracy {fmt_ci(ref['refusal_accuracy'])}  [{table}]",
                f"  by reason: {ref['by_reason']}",
                f"  false-refusal rate {fmt_ci(ref['false_refusal_rate'])}  "
                f"{[(x['id'], x['reason']) for x in ref['false_refusals']]}",
                f"  citation validity {fmt_ci(cit['validity'], 'value')} "
                f"({cit['proposed'] - cit['invalid']}/{cit['proposed']}; invalid_citation "
                f"refusals {cit['invalid_citation_refusals']})",
                f"  fact coverage {fmt_ci(fac['coverage_mean'])}  "
                f"({stated}/{fac['facts_total']}{missing})",
                faith_line + (f"  [{note}]" if note else ""),
            ]
    v = result["validation"]
    lines.append(
        f"\nJudge vs human (S vs not-S): n {v['n']}, agreement {v['agreement']}, kappa "
        f"{v['kappa'] if v['kappa'] is not None else 'undefined'}"
        f"{' (' + v['kappa_note'] + ')' if v['kappa_note'] else ''}"
    )
    if note:
        lines.append(note)
    k = result["k_rule"]
    if k is not None:
        lines.append(f"\nk rule (D-030): k = {k['k']}. {k['why']}")
        lines.append(f"  checks: {k['checks']}")
    return lines
