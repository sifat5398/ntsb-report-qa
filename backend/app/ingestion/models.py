"""Small immutable data types shared by the ingestion steps."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal


@dataclass(frozen=True, slots=True)
class Page:
    """Text of one page. `number` is 1-based, like the "Page N of M" header."""

    number: int
    text: str


RemovalReason = Literal["page_marker", "repeating_edge"]


@dataclass(frozen=True, slots=True)
class RemovedLine:
    """One line the cleaner deleted, kept so a human can audit the cleaning."""

    page: int
    line: str
    reason: RemovalReason


@dataclass(frozen=True, slots=True)
class CleanResult:
    pages: tuple[Page, ...]
    removed: tuple[RemovedLine, ...]
