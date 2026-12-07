"""DailyBudget: texts per Pacific quota day, kept on disk across runs (D-025)."""

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from app.embedding.base import DailyBudgetExceeded, DailyQuotaExceeded
from app.embedding.budget import DEFAULT_DAILY_TEXT_BUDGET, DailyBudget


class Now:
    def __init__(self, at: datetime) -> None:
        self.at = at

    def __call__(self) -> datetime:
        return self.at


# 2026-12-07 07:59 UTC is still 2026-12-06 in Pacific time (UTC-8 in December).
BEFORE_RESET = datetime(2026, 12, 7, 7, 59, tzinfo=UTC)


def test_default_keeps_a_margin_below_googles_1000() -> None:
    assert DEFAULT_DAILY_TEXT_BUDGET == 900


def test_texts_are_counted_and_kept_across_runs(tmp_path: Path) -> None:
    ledger = tmp_path / "usage.sqlite"
    now = Now(BEFORE_RESET)
    first = DailyBudget(ledger, 900, now=now)
    first.reserve(80)
    first.reserve(70)
    first.close()
    second = DailyBudget(ledger, 900, now=now)  # a new run, same day
    assert (second.used_today(), second.remaining()) == (150, 750)
    calls = second.conn.execute("SELECT http_calls FROM usage").fetchone()
    assert calls == (2,)


def test_over_the_budget_stops_with_a_clear_message_and_charges_nothing() -> None:
    budget = DailyBudget(None, 100, now=Now(BEFORE_RESET))
    budget.reserve(80)
    with pytest.raises(DailyBudgetExceeded) as info:
        budget.reserve(21)
    message = str(info.value)
    assert "80 of 100 texts already sent on quota day 2026-12-06" in message
    assert "next call needs 21" in message
    assert "Run again after 2026-12-07 00:00 PST" in message
    assert budget.used_today() == 80  # the refused call was not charged
    budget.reserve(20)  # exactly up to the limit is allowed
    assert budget.remaining() == 0
    assert isinstance(info.value, DailyQuotaExceeded)  # the CLI's exit-code-2 path


def test_the_day_resets_at_midnight_pacific(tmp_path: Path) -> None:
    now = Now(BEFORE_RESET)
    budget = DailyBudget(tmp_path / "usage.sqlite", 100, now=now)
    budget.reserve(100)
    with pytest.raises(DailyBudgetExceeded):
        budget.reserve(1)
    assert budget.resets_at() == datetime(2026, 12, 7, 8, 0, tzinfo=UTC)
    now.at += timedelta(minutes=1)  # 08:00 UTC = midnight Pacific
    assert (budget.quota_day(), budget.used_today()) == ("2026-12-07", 0)
    budget.reserve(100)
