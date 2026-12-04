"""Detect section headings in cleaned page text.

Rules come from measuring 5 real NTSB reports (DECISIONS.md D-018):

1. Template heading: the WHOLE line equals a known NTSB template heading,
   optionally followed by " (A1)"/" (A2)" in multi-aircraft reports.
   No blank-line condition: template headings are usually followed directly
   by text (a blank-line rule kept only 17 of 69 real matches).
2. ALL-CAPS heading (older narrative style, e.g. "PERSONNEL INFORMATION"):
   all letters uppercase, at least 4 letters, at most 6 words, no digits,
   AND a blank line or page edge before and after. The blank-line condition
   rejects short uppercase fragments such as "ENTERPRISES LLC" or "(35ME)".
3. Markdown heading ("# Title"), only for Markdown/text uploads.

Short lines in general are NOT headings: pypdf output has many short
lowercase fragments and table labels ("Held:", "Persons:").
"""

from __future__ import annotations

import re
from collections.abc import Sequence

TEMPLATE_HEADINGS = frozenset(
    {
        "Aviation Investigation Final Report",
        "Analysis",
        "Probable Cause and Findings",
        "Findings",
        "Factual Information",
        "History of Flight",
        "Pilot Information",
        "Pilot-rated passenger Information",
        "Aircraft and Owner/Operator Information",
        "Meteorological Information and Flight Plan",
        "Airport Information",
        "Wreckage and Impact Information",
        "Medical and Pathological Information",
        "Tests and Research",
        "Flight recorders",
        "Additional Information",
        "Previous Related Recommendations",
        "Administrative Information",
    }
)

_AIRCRAFT_SUFFIX = re.compile(r" \(A\d+\)$")
_MARKDOWN = re.compile(r"^#{1,6}\s+(\S.*?)\s*#*\s*$")
CAPS_MIN_LETTERS = 4
CAPS_MAX_WORDS = 6


def is_template_heading(line: str) -> bool:
    return _AIRCRAFT_SUFFIX.sub("", line) in TEMPLATE_HEADINGS


def is_caps_heading(lines: Sequence[str], i: int) -> bool:
    line = lines[i]
    letters = [c for c in line if c.isalpha()]
    if len(letters) < CAPS_MIN_LETTERS or not all(c.isupper() for c in letters):
        return False
    if len(line.split()) > CAPS_MAX_WORDS or any(c.isdigit() for c in line):
        return False
    blank_before = i == 0 or not lines[i - 1].strip()
    blank_after = i + 1 == len(lines) or not lines[i + 1].strip()
    return blank_before and blank_after


def heading_at(lines: Sequence[str], i: int, *, markdown: bool = False) -> str | None:
    """Return the section name if line i is a heading, else None.

    `lines` are the lines of ONE page; the page edge counts as a blank line.
    """
    line = lines[i].strip()
    if not line:
        return None
    if markdown:
        match = _MARKDOWN.match(line)
        if match:
            return match.group(1)
    if is_template_heading(line) or is_caps_heading(lines, i):
        return line
    return None
