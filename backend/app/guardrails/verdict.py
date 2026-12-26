"""What the question guard and the answer check return."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class Verdict:
    rules: tuple[str, ...] = ()  # why it was blocked; never the text itself

    @property
    def allowed(self) -> bool:
        return not self.rules
