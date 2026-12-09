"""The quote check and the page of a quote (DECISIONS.md D-017, D-029).

The prompt shows each chunk as reflow(text). The model's quote is accepted only
if normalize_ws(quote) is an exact substring of normalize_ws(reflow(chunk)):
the same view, so a quote like "twin-engine" (a line-end hyphen in the stored
text) matches. No Unicode folding: a curly quote rewritten as a straight one
fails, on purpose, until Phase 6 shows that this causes false refusals.

Page of a quote: reflow() and normalize_ws() change only whitespace, so the
non-whitespace characters of the view are exactly those of the stored text,
in the same order. The n-th non-whitespace character of the view therefore
maps to the n-th non-whitespace character of the stored text, and the chunk's
spans give its page. No second copy of the reflow rules is needed.
"""

from __future__ import annotations

import difflib
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Literal

from app.text_utils import normalize_ws, reflow

MIN_QUOTE_CHARS = 20
MAX_QUOTE_CHARS = 400

QuoteProblem = Literal["too_short", "too_long", "not_found"]


def prompt_view(chunk_text: str) -> str:
    """The text the citation check compares against (D-017)."""
    return normalize_ws(reflow(chunk_text))


@dataclass(frozen=True, slots=True)
class QuoteCheck:
    ok: bool
    problem: QuoteProblem | None
    quote: str  # normalize_ws(quote), what was compared; cut when truncated
    view_start: int | None  # position of the quote in the prompt view, when found
    truncated: bool = False  # an exact quote over MAX_QUOTE_CHARS, kept as a prefix


# ".", "?" or "!", then any closing quote marks or brackets, then a space or the end.
_SENTENCE_END = re.compile(r"[.?!][\"'\u201d\u2019)\]]*(?= |$)")


def truncate_quote(q: str) -> str:
    """A verbatim prefix of `q`, at most MAX_QUOTE_CHARS long: cut after the last sentence
    end (".", "?" or "!", maybe followed by closing quote marks or brackets, then a space)
    that leaves at least MIN_QUOTE_CHARS, else at the limit. Abbreviations such as "U.S."
    can count as an end; the prefix is still exact."""
    head = q[:MAX_QUOTE_CHARS]
    ends = [m.end() for m in _SENTENCE_END.finditer(q) if m.end() <= MAX_QUOTE_CHARS]
    ends = [e for e in ends if e >= MIN_QUOTE_CHARS]
    return q[: ends[-1]] if ends else head


def check_quote(quote: str, chunk_text: str) -> QuoteCheck:
    """Exact match after whitespace changes (D-017). A quote over MAX_QUOTE_CHARS that is
    exact is kept, cut to a prefix (truncated); one that is not exact fails (D-029)."""
    q = normalize_ws(quote)
    if len(q) < MIN_QUOTE_CHARS:
        return QuoteCheck(False, "too_short", q, None)
    start = prompt_view(chunk_text).find(q)
    if start < 0:
        return QuoteCheck(False, "not_found", q, None)
    if len(q) > MAX_QUOTE_CHARS:
        return QuoteCheck(True, None, truncate_quote(q), start, truncated=True)
    return QuoteCheck(True, None, q, start)


def stored_offset(chunk_text: str, view_position: int) -> int:
    """Offset in the stored chunk text of the character at `view_position` of the view."""
    view = prompt_view(chunk_text)
    if not 0 <= view_position < len(view) or view[view_position].isspace():
        raise ValueError("view_position must point at a non-whitespace character of the view")
    nth = sum(1 for ch in view[:view_position] if not ch.isspace())
    for offset, ch in enumerate(chunk_text):
        if not ch.isspace():
            if nth == 0:
                return offset
            nth -= 1
    raise AssertionError("the view has a character the stored text does not")  # D-017 broken


def page_at(spans: Sequence[Mapping[str, int]], offset: int) -> int:
    """Page of a stored-text offset. The chunk text is its span slices joined by '\\n'."""
    if not spans:
        raise ValueError("a chunk has at least one span")
    position = 0
    for span in spans:
        length = span["end"] - span["start"]
        if offset < position + length:
            return span["page"]
        position += length + 1  # the "\n" that joins two spans belongs to neither page
    raise ValueError(f"offset {offset} is past the end of the chunk")


def quote_page(chunk_text: str, spans: Sequence[Mapping[str, int]], check: QuoteCheck) -> int:
    """The page where an accepted quote starts."""
    if not check.ok or check.view_start is None:
        raise ValueError("only an accepted quote has a page")
    return page_at(spans, stored_offset(chunk_text, check.view_start))


def best_fuzzy_ratio(quote: str, chunk_text: str) -> float:
    """For the log only (D-029): the best difflib ratio between the quote and any
    window of the view with the same number of words. 1.0 = exact match."""
    q_words = normalize_ws(quote).split()
    v_words = prompt_view(chunk_text).split()
    if not q_words or not v_words:
        return 0.0
    n = min(len(q_words), len(v_words))
    q = " ".join(q_words)
    matcher = difflib.SequenceMatcher(autojunk=False)
    matcher.set_seq2(q)
    best = 0.0
    for i in range(len(v_words) - n + 1):
        matcher.set_seq1(" ".join(v_words[i : i + n]))
        if matcher.real_quick_ratio() <= best or matcher.quick_ratio() <= best:
            continue
        best = max(best, matcher.ratio())
    return round(best, 4)
