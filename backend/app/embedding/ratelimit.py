"""Sliding-window rate limiter: TEXTS per minute AND estimated tokens per minute.

Free tier of gemini-embedding-001 (Rate Limit page, D-020): 100 per minute and
1,000 per day, where EVERY TEXT inside a batch counts as one. Measured on
2026-12-07: peak RPD 261/1K after about 245 new texts in a handful of HTTP calls.
HTTP calls are counted separately by Google (the "Total requests" chart) and are
not what the limits count. Tokens: 30K per minute.

We stay below both with a margin: 80 texts and 25K estimated tokens per minute.
A batch therefore holds at most 80 texts. The daily limit is DailyBudget's job.
The clock and sleep functions are injectable so tests never really sleep.
"""

from __future__ import annotations

import time
from collections import deque
from collections.abc import Callable

DEFAULT_MAX_TEXTS_PER_MIN = 80  # Google: 100
DEFAULT_MAX_TOKENS_PER_MIN = 25_000  # Google: 30K


def estimate_tokens(text: str) -> int:
    """Deliberately high estimate: 3 characters per token.

    Measured on NTSB text: 4.2 to 4.4 characters per token (D-020). The API returns no
    token counts, so this estimate is all we have; overestimating only slows us down.
    """
    return len(text) // 3 + 1


class RateLimiter:
    def __init__(
        self,
        max_texts: int = DEFAULT_MAX_TEXTS_PER_MIN,
        max_tokens: int = DEFAULT_MAX_TOKENS_PER_MIN,
        window_seconds: float = 60.0,
        *,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self.max_texts = max_texts
        self.max_tokens = max_tokens
        self.window = window_seconds
        self.clock = clock
        self.sleep = sleep
        self.events: deque[tuple[float, int, int]] = deque()  # (time, texts, est. tokens)
        self.waited_seconds = 0.0

    def acquire(self, texts: int, tokens: int) -> None:
        """Block until one HTTP call carrying `texts` texts and `tokens` tokens fits."""
        if texts < 1:
            raise ValueError("A call must carry at least 1 text")
        if texts > self.max_texts:
            raise ValueError(f"One call of {texts} texts exceeds the {self.max_texts}/min limit")
        if tokens > self.max_tokens:
            raise ValueError(f"One call of {tokens} tokens exceeds the {self.max_tokens} limit")
        while True:
            now = self.clock()
            while self.events and self.events[0][0] <= now - self.window:
                self.events.popleft()
            used_texts = sum(n for _, n, _ in self.events)
            used_tokens = sum(t for _, _, t in self.events)
            if used_texts + texts <= self.max_texts and used_tokens + tokens <= self.max_tokens:
                self.events.append((now, texts, tokens))
                return
            wait = max(self.events[0][0] + self.window - now, 0.01)
            self.waited_seconds += wait
            self.sleep(wait)
