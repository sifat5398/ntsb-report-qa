"""Question limits per client address and in total (T7, D-034). Counters in memory.

- Per minute: a sliding window of 60 seconds.
- Per day: the UTC day, for an address and for the whole app.
- Only accepted requests count, so a blocked client does not extend its own wait. An
  accepted request counts even if its body is then rejected with 422.
- Memory is bounded twice. An address is stored only when a request is accepted, so the
  daily total caps the new addresses per day; `max_addresses` is a hard cap on top, and
  the address whose last accepted request is oldest is dropped first.

A restart resets everything. Each server process has its own counters, so run one worker.
`check()` does not await, so requests on one event loop cannot interleave inside it.
"""

from __future__ import annotations

import math
import time
from collections import OrderedDict, deque
from collections.abc import Callable
from dataclasses import dataclass, field

MINUTE_S = 60.0
DAY_S = 86_400


@dataclass(frozen=True, slots=True)
class QuestionLimits:
    per_minute_per_ip: int
    per_day_per_ip: int
    per_day_total: int
    max_addresses: int

    def __post_init__(self) -> None:
        if min(self.per_minute_per_ip, self.per_day_per_ip, self.per_day_total) < 1:
            raise ValueError("every limit must be at least 1")
        if self.max_addresses < 1:
            raise ValueError("max_addresses must be at least 1")


@dataclass(frozen=True, slots=True)
class Blocked:
    reason: str  # "per_minute", "per_day" or "per_day_total"
    retry_after_s: int  # at least 1


@dataclass(slots=True)
class _Client:
    recent: deque[float] = field(default_factory=deque)  # accepted, last 60 seconds
    today: int = 0


class QuestionLimiter:
    def __init__(self, limits: QuestionLimits, clock: Callable[[], float] = time.time) -> None:
        self.limits = limits
        self._clock = clock  # seconds since the epoch (UTC)
        self._clients: OrderedDict[str, _Client] = OrderedDict()  # oldest accepted first
        self._day = int(clock() // DAY_S)
        self._total_today = 0

    @property
    def tracked(self) -> int:
        return len(self._clients)

    def check(self, address: str) -> Blocked | None:
        """None: accepted and counted. Otherwise why not, and how long to wait."""
        now = self._clock()
        self._start_new_day(now)
        to_midnight = (self._day + 1) * DAY_S - now
        if self._total_today >= self.limits.per_day_total:
            return _blocked("per_day_total", to_midnight)
        client = self._clients.get(address)
        if client is not None:
            if client.today >= self.limits.per_day_per_ip:
                return _blocked("per_day", to_midnight)
            _forget_old(client, now)
            if len(client.recent) >= self.limits.per_minute_per_ip:
                return _blocked("per_minute", client.recent[0] + MINUTE_S - now)
        else:
            client = self._clients[address] = _Client()
        client.recent.append(now)
        client.today += 1
        self._total_today += 1
        self._clients.move_to_end(address)
        while len(self._clients) > self.limits.max_addresses:
            self._clients.popitem(last=False)
        return None

    def _start_new_day(self, now: float) -> None:
        day = int(now // DAY_S)
        if day <= self._day:  # a clock set back must not give everybody a new day
            return
        self._day, self._total_today = day, 0
        for address, client in list(self._clients.items()):
            client.today = 0
            _forget_old(client, now)
            if not client.recent:  # the last minute still counts across midnight
                del self._clients[address]


def _forget_old(client: _Client, now: float) -> None:
    while client.recent and now - client.recent[0] >= MINUTE_S:
        client.recent.popleft()


def _blocked(reason: str, wait_s: float) -> Blocked:
    return Blocked(reason, max(1, math.ceil(wait_s)))
