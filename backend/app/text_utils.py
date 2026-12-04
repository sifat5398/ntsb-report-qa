"""Text helpers for display, prompts and citation checks.

Stored chunk text is NEVER reflowed: it stays an exact slice of the cleaned
page text (DECISIONS.md D-017). These helpers make derived views of it.
"""

from __future__ import annotations

import re

_PARAGRAPH_BREAK = re.compile(r"\n[ \t]*\n\s*")


def normalize_ws(text: str) -> str:
    """Collapse every run of whitespace (spaces, tabs, line breaks) into one space."""
    return " ".join(text.split())


def _join_lines(lines: list[str]) -> str:
    out = ""
    for line in (ln.strip() for ln in lines):
        if not line:
            continue
        if not out:
            out = line
        elif out.endswith("-") and len(out) > 1 and not out[-2].isspace():
            # Line-end hyphens in NTSB text were all real ("twin-" + "engine"),
            # so keep the hyphen and add no space. A lone " -" still gets a space.
            out += line
        else:
            out += " " + line
    return out


def reflow(text: str) -> str:
    """Turn single line breaks into spaces and keep blank lines as paragraph breaks.

    For display and prompts only.
    """
    paragraphs = (_join_lines(p.split("\n")) for p in _PARAGRAPH_BREAK.split(text))
    return "\n\n".join(p for p in paragraphs if p)
