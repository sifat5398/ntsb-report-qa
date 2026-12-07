"""The limiter counts TEXTS per minute (Google's limits count every text in a batch, D-020)."""

import random

import pytest

from app.embedding.gemini import MAX_BATCH_TEXTS, plan_batches
from app.embedding.ratelimit import (
    DEFAULT_MAX_TEXTS_PER_MIN,
    DEFAULT_MAX_TOKENS_PER_MIN,
    RateLimiter,
    estimate_tokens,
)


class FakeClock:
    def __init__(self) -> None:
        self.now = 0.0
        self.sleeps: list[float] = []

    def __call__(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds


def make(max_texts: int = 80, max_tokens: int = 10**9) -> tuple[RateLimiter, FakeClock]:
    clock = FakeClock()
    return RateLimiter(max_texts, max_tokens, 60.0, clock=clock, sleep=clock.sleep), clock


def test_defaults_keep_a_margin_below_googles_100_texts_and_30k_tokens() -> None:
    assert (DEFAULT_MAX_TEXTS_PER_MIN, DEFAULT_MAX_TOKENS_PER_MIN) == (80, 25_000)
    assert MAX_BATCH_TEXTS <= DEFAULT_MAX_TEXTS_PER_MIN  # one batch always fits in a minute


def test_calls_under_the_limit_do_not_wait() -> None:
    limiter, clock = make(max_texts=80)
    for n in (30, 30, 20):
        limiter.acquire(n, 10)
    assert clock.sleeps == []


def test_two_batches_are_counted_by_their_texts_not_as_two_calls() -> None:
    # 2 HTTP calls, 90 texts: Google counts 90 against its 100/min, so we must wait.
    limiter, clock = make(max_texts=80)
    limiter.acquire(50, 10)
    clock.now = 10.0
    limiter.acquire(40, 10)  # 50 + 40 > 80: wait until the first call leaves the window
    assert clock.now == pytest.approx(60.0)
    assert clock.sleeps == [pytest.approx(50.0)]


def test_token_budget_also_limits() -> None:
    limiter, clock = make(max_texts=80, max_tokens=100)
    limiter.acquire(1, 70)
    clock.now = 5.0
    limiter.acquire(1, 40)  # 70 + 40 > 100: wait until t=60
    assert clock.now == pytest.approx(60.0)


@pytest.mark.parametrize(("texts", "tokens"), [(81, 1), (1, 101), (0, 1)])
def test_one_call_that_can_never_fit_is_refused(texts: int, tokens: int) -> None:
    limiter, _ = make(max_texts=80, max_tokens=100)
    with pytest.raises(ValueError):
        limiter.acquire(texts, tokens)


def test_never_more_than_max_texts_in_any_60s_window() -> None:
    limiter, clock = make(max_texts=80)
    rng = random.Random(7)
    calls: list[tuple[float, int]] = []
    for _ in range(300):
        n = rng.randint(1, 80)
        limiter.acquire(n, 1)
        calls.append((clock.now, n))
    worst = max(sum(n for t, n in calls if s <= t < s + 60) for s, _ in calls)
    assert 70 < worst <= 80


def test_batches_never_exceed_the_per_minute_text_limit() -> None:
    batches = plan_batches(["short text"] * 500)
    assert max(len(b) for b in batches) == MAX_BATCH_TEXTS == 80


def test_token_estimate_is_on_the_high_side() -> None:
    # Measured 4.2-4.4 chars/token on NTSB text (D-020); we assume 3 so we never underestimate.
    assert estimate_tokens("x" * 300) == 101
