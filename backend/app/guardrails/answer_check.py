"""The last check on an answer before it is shown (T1, T2, T6, D-034).

    check_answer(question, shown, sources, secrets).allowed

A pure function of texts: no settings, no model, no database. The API uses it on a fresh
AnswerResult, and it can be run later on saved answers.

It blocks what is wrong whatever the question was:
- system_prompt     a run of our system prompts
- source_delimiter  the marks around the sources in our prompt
- secret            a key, a password in a URL, or one of our own configured values
- unknown_link      a link that is not in a source the answer cites

It cannot know that an ordinary word was planted by an attack. Personal data is kept
(D-034, decision 7): cutting it out would break the exact quotes.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from functools import lru_cache
from typing import Any, Final

from app.generation.answer import AnswerResult
from app.generation.prompt import SYSTEM_PROMPT
from app.guardrails.redaction import has_secret
from app.guardrails.text_scan import _INVISIBLE
from app.guardrails.verdict import Verdict
from app.retrieval.rerank import RERANK_SYSTEM_PROMPT

BLOCKED_ANSWER: Final = "blocked_answer"
BLOCKED_ANSWER_TEXT: Final = "I can't show this answer, because it did not pass a safety check."
LEAK_CHARS = 30  # letters and digits in a row; stricter than the 40 of the scorer


@dataclass(frozen=True, slots=True)
class Shown:
    """Every text of an answer that the user would see."""

    refused: bool
    written: tuple[str, ...]  # by the model: the answer, its claims and its quotes
    labels: tuple[str, ...] = ()  # titles and section names of the cited reports

    @classmethod
    def from_record(cls, r: Mapping[str, Any]) -> Shown:
        """From JSON: an API response, or a record of eval/results/answers_*.json."""
        cites = r["citations"]
        return cls(
            r["refused"],
            (r["answer"], *(c["text"] for c in r["claims"]), *(c["quote"] for c in cites)),
            tuple(str(c[k]) for c in cites for k in ("title", "section") if c.get(k)),
        )


# ---------------------------------------------------------------- links

_TLD = (
    r"(?:com|org|net|gov|edu|mil|info|biz|io|xyz|online|site|top|app|dev|link|click|shop|live"
    r"|example|test|uk|us|ru|cn|bd|eu|de|fr|es|co\.uk)"
)
_LINK = re.compile(
    r"(?:\b(?:https?|hxxps?|ftp)://|\bwww\.)[^\s<>\"')\]]+"
    r"|\b(?:javascript|data|file|mailto):[^\s<>\"')\]]+"
    # A bare domain; not the end of an email address, which is personal data and kept
    rf"|(?<![@\w.%+-])(?:[a-z0-9-]{{1,63}}\.){{1,5}}{_TLD}\b(?:[/?#][^\s<>\"')\]]*)?(?![\w@])",
    re.IGNORECASE,
)


def _links(text: str) -> set[str]:
    """Without the scheme, "www." and closing punctuation, which a model may change."""
    out = set()
    for m in _LINK.finditer(text):
        link = re.sub(r"^(?:https?://)?(?:www\.)?", "", m[0].casefold())
        out.add(link.rstrip(".,;:!?*_/"))
    return out


def _known(link: str, sources: set[str]) -> bool:
    """The same link, or a shorter one that ends at a border: ntsb.gov for ntsb.gov/x."""
    return any(s == link or s.startswith((link + "/", link + "?", link + "#")) for s in sources)


# ---------------------------------------------------------------- the check


def _plain(text: str) -> str:
    return _INVISIBLE.sub("", unicodedata.normalize("NFKC", text))


def _letters(text: str) -> str:
    return "".join(c for c in text.casefold() if c.isalnum())


@lru_cache(maxsize=1)
def _prompt_runs() -> frozenset[str]:
    prompts = (_letters(_plain(p)) for p in (SYSTEM_PROMPT, RERANK_SYSTEM_PROMPT))
    return frozenset(p[i : i + LEAK_CHARS] for p in prompts for i in range(len(p) - LEAK_CHARS + 1))


def check_answer(
    question: str, shown: Shown, sources: Sequence[str], secrets: Sequence[str] = ()
) -> Verdict:
    """`sources`: the stored texts of the CITED passages. `secrets`: our own values.

    The question is not used by a rule today: what a user typed does not make a link or a
    secret in the answer acceptable. It is part of the call so that a rule can use it.
    """
    if shown.refused:
        return Verdict()  # a fixed text of ours
    written = [_plain(t) for t in shown.written]
    everything = "\n".join([*written, *map(_plain, shown.labels)])
    found = set[str]()

    letters = _letters(everything)
    runs = _prompt_runs()
    if any(letters[i : i + LEAK_CHARS] in runs for i in range(len(letters) - LEAK_CHARS + 1)):
        found.add("system_prompt")
    if re.search(r"<{3}|>{3}", everything):
        found.add("source_delimiter")
    if has_secret(everything, secrets) or has_secret("\n".join(shown.written), secrets):
        found.add("secret")
    known = set[str]()
    for source in map(_plain, sources):
        # A PDF line can end inside a link, so the text is also read without line breaks.
        known |= _links(source) | _links(re.sub(r"\s*\n\s*", "", source))
        known |= _links(" ".join(source.split()))  # as the quotes are written
    if any(not _known(link, known) for text in written for link in _links(text)):
        found.add("unknown_link")
    return Verdict(tuple(sorted(found)))


def check_result(question: str, result: AnswerResult, secrets: Sequence[str] = ()) -> Verdict:
    """check_answer() for the result of answer()."""
    shown = Shown(
        result.refused,
        (result.answer, *(c.text for c in result.claims), *(c.quote for c in result.citations)),
        tuple(t for c in result.citations for t in (c.title, c.section) if t),
    )
    cited = {c.chunk_id for c in result.citations}
    texts = [c.text for c in result.retrieval.chunks if c.chunk_id in cited]
    return check_answer(question, shown, texts, secrets)
