import pytest

from app.embedding.ratelimit import RateLimiter, estimate_tokens


class FakeClock:
    def __init__(self) -> None:
        self.now = 0.0
        self.sleeps: list[float] = []

    def __call__(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds


def make(max_requests: int = 3, max_tokens: int = 100) -> tuple[RateLimiter, FakeClock]:
    clock = FakeClock()
    return RateLimiter(max_requests, max_tokens, 60.0, clock=clock, sleep=clock.sleep), clock


def test_requests_under_the_limit_do_not_wait() -> None:
    limiter, clock = make()
    for _ in range(3):
        limiter.acquire(10)
    assert clock.sleeps == []


def test_request_over_the_limit_waits_for_the_window() -> None:
    limiter, clock = make(max_requests=3)
    for t in (0.0, 10.0, 20.0):
        clock.now = t
        limiter.acquire(1)
    clock.now = 30.0
    limiter.acquire(1)  # must wait until the first request (t=0) leaves the window
    assert clock.now == pytest.approx(60.0)
    assert clock.sleeps == [pytest.approx(30.0)]


def test_token_budget_also_limits() -> None:
    limiter, clock = make(max_requests=100, max_tokens=100)
    limiter.acquire(70)
    clock.now = 5.0
    limiter.acquire(40)  # 70 + 40 > 100: wait until t=60
    assert clock.now == pytest.approx(60.0)


def test_one_request_larger_than_the_budget_is_refused() -> None:
    limiter, _ = make(max_tokens=100)
    with pytest.raises(ValueError):
        limiter.acquire(101)


def test_never_more_than_max_requests_in_any_60s_window() -> None:
    limiter, clock = make(max_requests=90, max_tokens=10**9)
    times = []
    for _ in range(300):
        limiter.acquire(1)
        times.append(clock.now)
    assert max(sum(1 for t in times if s <= t < s + 60) for s in times) <= 90


def test_token_estimate_is_on_the_high_side() -> None:
    # Measured 4.2-4.4 chars/token on NTSB text (D-020); we assume 3 so we never underestimate.
    assert estimate_tokens("x" * 300) == 101
