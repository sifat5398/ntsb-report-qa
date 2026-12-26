"""The limiter, the client address and the pinned limits (D-034). No server, fake clock."""

from pathlib import Path

import pytest

from app.config import Settings
from app.guardrails.client_ip import UNKNOWN, client_address
from app.guardrails.limits import Blocked, QuestionLimiter, QuestionLimits

DAY = 86_400
MIDNIGHT = 20_454.0 * DAY


class Clock:
    now = MIDNIGHT + DAY / 2

    def __call__(self) -> float:
        return self.now


def limiter(
    minute: int = 5, day: int = 30, total: int = 200, addresses: int = 1_000
) -> tuple[QuestionLimiter, Clock]:
    clock = Clock()
    return QuestionLimiter(QuestionLimits(minute, day, total, addresses), clock), clock


def test_the_defaults_are_the_approved_values() -> None:
    names = ("ask_per_minute_per_ip", "ask_per_day_per_ip", "ask_per_day_total",
             "ask_max_document_ids", "ask_max_body_bytes", "rate_limit_max_addresses",
             "trusted_proxy")  # fmt: skip
    fields = Settings.model_fields
    assert [fields[n].default for n in names] == [5, 30, 200, 20, 16_384, 1_000, False]


def test_the_minute_is_a_sliding_window() -> None:
    lim, clock = limiter(minute=2)
    start = clock.now
    assert lim.check("a") is None
    clock.now = start + 30
    assert lim.check("a") is None
    clock.now = start + 59.5
    assert lim.check("a") == Blocked("per_minute", 1)
    clock.now = start + 60
    assert lim.check("a") is None
    assert lim.check("a") == Blocked("per_minute", 30)


def test_waiting_as_told_is_enough_even_when_the_client_kept_trying() -> None:
    lim, clock = limiter(minute=1)
    lim.check("a")
    clock.now += 0.4
    blocked = lim.check("a")
    assert blocked is not None and blocked.retry_after_s == 60
    for _ in range(50):
        lim.check("a")
    clock.now += blocked.retry_after_s
    assert lim.check("a") is None


def test_the_day_is_the_utc_day() -> None:
    lim, clock = limiter(minute=5, day=2)
    clock.now = MIDNIGHT + DAY - 200
    assert [lim.check("a"), lim.check("a")] == [None, None]
    assert lim.check("a") == Blocked("per_day", 200)
    clock.now = MIDNIGHT + DAY - 0.5
    assert lim.check("a") == Blocked("per_day", 1)
    clock.now = MIDNIGHT + DAY
    assert lim.check("a") is None


def test_the_last_minute_still_counts_across_midnight() -> None:
    lim, clock = limiter(minute=2)
    clock.now = MIDNIGHT + DAY - 10
    lim.check("a"), lim.check("a")
    clock.now = MIDNIGHT + DAY + 10
    assert lim.check("a") == Blocked("per_minute", 40)


def test_the_total_blocks_everybody_until_midnight() -> None:
    lim, clock = limiter(total=3)
    assert [lim.check(x) for x in "abc"] == [None] * 3
    assert lim.check("d") == Blocked("per_day_total", DAY // 2)
    clock.now = MIDNIGHT + DAY
    assert lim.check("d") is None


def test_a_clock_set_back_does_not_start_a_new_day() -> None:
    lim, clock = limiter(day=1)
    lim.check("a")
    clock.now -= DAY
    assert lim.check("a") is not None


def test_blocked_addresses_use_no_memory_with_the_real_limits() -> None:
    lim, clock = limiter()
    for i in range(20_000):
        lim.check(f"fake-{i}")
    assert lim.tracked == 200  # the daily total stops new entries far below the cap
    clock.now += DAY
    lim.check("a")
    assert lim.tracked == 1


def test_the_cap_drops_the_address_that_was_accepted_longest_ago() -> None:
    lim, _ = limiter(minute=2, total=10_000, addresses=3)
    for x in ("a", "b", "c", "a", "d"):  # a is refreshed, so b is the oldest
        assert lim.check(x) is None
    assert lim.tracked == 3
    assert lim.check("a") is not None  # still remembered
    assert lim.check("b") is None  # forgotten: the known cost of the cap
    for i in range(1_000):
        lim.check(str(i))
    assert lim.tracked == 3


@pytest.mark.parametrize("bad", [(0, 1, 1, 1), (1, 0, 1, 1), (1, 1, 0, 1), (1, 1, 1, 0)])
def test_a_limit_of_zero_is_a_mistake(bad: tuple[int, int, int, int]) -> None:
    with pytest.raises(ValueError):
        QuestionLimits(*bad)


@pytest.mark.parametrize(
    ("direct", "header", "trusted", "expected"),
    [
        ("198.51.100.1", ["192.0.2.1"], False, "198.51.100.1"),
        ("10.0.0.1", ["192.0.2.1, 198.51.100.7"], True, "198.51.100.7"),
        ("10.0.0.1", ["192.0.2.1", "198.51.100.7"], True, "198.51.100.7"),  # two headers
        ("10.0.0.1", [], True, "10.0.0.1"),
        ("10.0.0.1", ["192.0.2.1, junk"], True, "10.0.0.1"),  # never the client's own entry
        ("10.0.0.1", ["192.0.2.1,"], True, "10.0.0.1"),
        ("2001:db8:1:2:aaaa::1", [], False, "2001:db8:1:2::/64"),
        ("2001:db8:1:2:bbbb::9", [], False, "2001:db8:1:2::/64"),
        ("::ffff:198.51.100.1", [], False, "198.51.100.1"),
        ("fe80::1%en0", [], False, "fe80::/64"),
        ("testclient", [], False, "testclient"),
        (None, ["192.0.2.1"], False, UNKNOWN),
    ],
)
def test_client_address(
    direct: str | None, header: list[str], trusted: bool, expected: str
) -> None:
    assert client_address(direct, header, trusted_proxy=trusted) == expected


def test_only_the_api_uses_the_limiter() -> None:
    """The evaluation scripts call answer() directly and must never be limited."""
    root = Path(__file__).resolve().parents[3]
    files = [*(root / "scripts").glob("*.py"), *(root / "backend/app").rglob("*.py")]
    users = {
        str(p.relative_to(root))
        for p in files
        if "app.guardrails" in p.read_text(encoding="utf-8") and "guardrails" not in p.parts
    }
    # app/__init__.py is loaded by the scripts too, and may use the log redaction only.
    assert users == {"backend/app/api/ask.py", "backend/app/main.py", "backend/app/__init__.py"}
    package = (root / "backend/app/__init__.py").read_text(encoding="utf-8")
    assert package.count("app.guardrails") == package.count("app.guardrails.redaction import") == 1
    redaction = (root / "backend/app/guardrails/redaction.py").read_text(encoding="utf-8")
    assert "app.guardrails" not in redaction
    assert not any(
        "app.main" in p.read_text(encoding="utf-8") for p in (root / "scripts").glob("*.py")
    )
