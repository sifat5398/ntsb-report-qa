"""Sliding-window rate limiter: requests per minute AND estimated tokens per minute.

Free-tier limits for gemini-embedding-001: 100 requests/min and 30K tokens/min.
We stay below both with a margin (90 requests, 25K estimated tokens).
The clock and sleep functions are injectable so tests never really sleep.
"""

from __future__ import annotations

import time
from collections import deque
from collections.abc import Callable

DEFAULT_MAX_REQUESTS_PER_MIN = 90
DEFAULT_MAX_TOKENS_PER_MIN = 25_000


def estimate_tokens(text: str) -> int:
    """Deliberately high estimate: 3 characters per token.

    Measured on NTSB text: 4.2 to 4.4 characters per token (D-020). The API returns no
    token counts, so this estimate is all we have; overestimating only slows us down.
    """
    return len(text) // 3 + 1


class RateLimiter:
    def __init__(
        self,
        max_requests: int = DEFAULT_MAX_REQUESTS_PER_MIN,
        max_tokens: int = DEFAULT_MAX_TOKENS_PER_MIN,
        window_seconds: float = 60.0,
        *,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self.max_requests = max_requests
        self.max_tokens = max_tokens
        self.window = window_seconds
        self.clock = clock
        self.sleep = sleep
        self.events: deque[tuple[float, int]] = deque()  # (time, estimated tokens)
        self.waited_seconds = 0.0

    def acquire(self, tokens: int) -> None:
        """Block until one request with `tokens` estimated tokens fits in the window."""
        if tokens > self.max_tokens:
            raise ValueError(f"One request of {tokens} tokens exceeds the {self.max_tokens} limit")
        while True:
            now = self.clock()
            while self.events and self.events[0][0] <= now - self.window:
                self.events.popleft()
            used = sum(t for _, t in self.events)
            if len(self.events) < self.max_requests and used + tokens <= self.max_tokens:
                self.events.append((now, tokens))
                return
            wait = max(self.events[0][0] + self.window - now, 0.01)
            self.waited_seconds += wait
            self.sleep(wait)
