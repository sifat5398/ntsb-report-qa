"""Daily budget of embedded TEXTS, remembered across runs (D-025).

Google's free tier allows 1,000 embedded texts per day (every text in a batch
counts, D-020). The day resets at midnight Pacific time. We stop at 900 to
keep a margin, with exit code 2 in the ingest command: progress is saved, so
the next run (after the reset) continues where this one stopped.

The ledger is a small SQLite file (data/cache/usage.sqlite, git-ignored). It
only knows what GeminiEmbedder on THIS machine sent; the dashboard is the truth.
Texts are charged BEFORE each HTTP call, retries included: a failed call may or
may not count at Google, so we assume it does.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from app.embedding.base import DailyBudgetExceeded

GOOGLE_DAILY_TEXT_LIMIT = 1_000
DEFAULT_DAILY_TEXT_BUDGET = 900
QUOTA_TIMEZONE = ZoneInfo("America/Los_Angeles")  # Gemini API daily limits reset here


def utc_now() -> datetime:
    return datetime.now(UTC)


class DailyBudget:
    def __init__(
        self,
        path: Path | None,
        limit: int = DEFAULT_DAILY_TEXT_BUDGET,
        *,
        now: Callable[[], datetime] = utc_now,
        unit: str = "texts",
        provider_limit: int = GOOGLE_DAILY_TEXT_LIMIT,
    ) -> None:
        """`path=None` keeps the ledger in memory (tests, and calls that can never send).

        `unit` and `provider_limit` only change the stop message: the answer model
        uses the same ledger to count requests (D-029).
        """
        self.unit = unit
        self.provider_limit = provider_limit
        if path is not None:
            path.parent.mkdir(parents=True, exist_ok=True)
        self.path = path
        self.limit = limit
        self.now = now
        self.conn = sqlite3.connect(":memory:" if path is None else path, isolation_level=None)
        self.conn.execute(
            "CREATE TABLE IF NOT EXISTS usage ("
            " quota_day TEXT PRIMARY KEY, texts INTEGER NOT NULL, http_calls INTEGER NOT NULL)"
        )

    def quota_day(self) -> str:
        return self.now().astimezone(QUOTA_TIMEZONE).date().isoformat()

    def resets_at(self) -> datetime:
        """The next midnight in Pacific time, as an aware datetime."""
        local = self.now().astimezone(QUOTA_TIMEZONE)
        midnight = datetime.combine(local.date() + timedelta(days=1), datetime.min.time())
        return midnight.replace(tzinfo=QUOTA_TIMEZONE)

    def used_today(self) -> int:
        row = self.conn.execute(
            "SELECT texts FROM usage WHERE quota_day = ?", (self.quota_day(),)
        ).fetchone()
        return int(row[0]) if row else 0

    def remaining(self) -> int:
        return max(self.limit - self.used_today(), 0)

    def reserve(self, texts: int) -> None:
        """Charge `texts` to today's budget before one HTTP call, or refuse the call."""
        day = self.quota_day()
        self.conn.execute("BEGIN IMMEDIATE")  # two runs at once cannot both pass the check
        try:
            row = self.conn.execute(
                "SELECT texts FROM usage WHERE quota_day = ?", (day,)
            ).fetchone()
            used = int(row[0]) if row else 0
            if used + texts > self.limit:
                raise DailyBudgetExceeded(self.stop_message(used, texts))
            self.conn.execute(
                "INSERT INTO usage (quota_day, texts, http_calls) VALUES (?, ?, 1)"
                " ON CONFLICT (quota_day) DO UPDATE"
                " SET texts = texts + excluded.texts, http_calls = http_calls + 1",
                (day, texts),
            )
        except BaseException:
            self.conn.execute("ROLLBACK")
            raise
        self.conn.execute("COMMIT")

    def stop_message(self, used: int, texts: int) -> str:
        reset = self.resets_at()
        return (
            f"Daily {self.unit[:-1]} budget reached: {used} of {self.limit} {self.unit} already "
            f"sent on quota day {self.quota_day()} (Pacific time; Google's limit is "
            f"{self.provider_limit:,}), "
            f"and the next call needs {texts}. Progress is saved. Run again after "
            f"{reset:%Y-%m-%d %H:%M %Z} ({reset.astimezone():%Y-%m-%d %H:%M} your time)."
        )

    def close(self) -> None:
        self.conn.close()
