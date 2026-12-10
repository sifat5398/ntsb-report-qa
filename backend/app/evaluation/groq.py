"""Groq as the judge model, over plain HTTPS (httpx) (D-030, pre-registration item 5).

Same safety rules as the Gemini clients (D-020, D-025, D-029):
- The key goes in the Authorization header, never in a URL, and is removed from
  every error message and from repr().
- `max_requests_per_run` is a hard cap on HTTP calls, retries included.
- Every call is charged to a daily TOKEN ledger BEFORE it is sent: the estimate
  (prompt characters / 3 + the output limit) is reserved, then corrected to the
  tokens Groq reports. The ledger stops at 150K of Groq's 200K tokens/day. It
  counts by UTC day (Groq's reset time is not documented for this tier; the probe
  reads the rate-limit headers). It only knows what this machine sent.
- A pacer keeps the tokens of the last 60 s under 7,000 (Groq allows 8,000/min).
- 429 per minute, 5xx and network errors: at most 3 attempts with backoff.
  A daily 429 stops at once.

gpt-oss is a reasoning model: its reasoning tokens count as output tokens and
toward every token limit, so the output limit covers reasoning plus the JSON.
`GroqJudgeModel` has the AnswerModel interface, so the answer cache class
(app.generation.cache) caches its replies in its own file.
"""

from __future__ import annotations

import json
import logging
import random
import re
import sqlite3
import time
from collections import deque
from collections.abc import Callable
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
from pydantic import SecretStr

from app.generation.model import JsonSchema, ModelError, ModelReply, ModelUnavailable

BASE_URL = "https://api.groq.com/openai/v1"
GROQ_DAILY_TOKEN_LIMIT = 200_000
DEFAULT_DAILY_TOKEN_BUDGET = 150_000
TOKENS_PER_MINUTE = 7_000  # under Groq's 8,000 for this model
JUDGE_MAX_OUTPUT_TOKENS = 2_048  # reasoning + JSON
JUDGE_TEMPERATURE = 0.0
REASONING_EFFORT = "low"
REQUEST_TIMEOUT_S = 60.0
MAX_ATTEMPTS = 3
MAX_RETRY_DELAY = 60.0
CHARS_PER_TOKEN_ESTIMATE = 3  # safe side: real text is ~4.2 chars/token (D-025)

log = logging.getLogger("ntsb.judge.groq")


class JudgeBudgetExceeded(ModelUnavailable):
    """The day's judge token budget would be passed: nothing was sent."""


def utc_now() -> datetime:
    return datetime.now(UTC)


def settings_key(
    max_output_tokens: int = JUDGE_MAX_OUTPUT_TOKENS,
    temperature: float = JUDGE_TEMPERATURE,
    reasoning_effort: str = REASONING_EFFORT,
) -> str:
    """Everything besides the prompt that changes the reply (part of the cache key)."""
    return (
        f"temperature={temperature};max_completion_tokens={max_output_tokens};"
        f"reasoning_effort={reasoning_effort};response_format=json_schema_strict"
    )


def estimate_tokens(system: str, prompt: str, max_output: int) -> int:
    return (len(system) + len(prompt)) // CHARS_PER_TOKEN_ESTIMATE + max_output


class TokenLedger:
    """Judge tokens per UTC day, kept in SQLite across runs. `path=None`: in memory."""

    def __init__(
        self,
        path: Path | None,
        limit: int = DEFAULT_DAILY_TOKEN_BUDGET,
        *,
        now: Callable[[], datetime] = utc_now,
    ) -> None:
        if path is not None:
            path.parent.mkdir(parents=True, exist_ok=True)
        self.limit = limit
        self.now = now
        self.conn = sqlite3.connect(":memory:" if path is None else path, isolation_level=None)
        self.conn.execute(
            "CREATE TABLE IF NOT EXISTS usage ("
            " day TEXT PRIMARY KEY, tokens INTEGER NOT NULL, http_calls INTEGER NOT NULL)"
        )

    def day(self) -> str:
        return self.now().astimezone(UTC).date().isoformat()

    def used_today(self) -> int:
        row = self.conn.execute("SELECT tokens FROM usage WHERE day = ?", (self.day(),)).fetchone()
        return int(row[0]) if row else 0

    def calls_today(self) -> int:
        row = self.conn.execute(
            "SELECT http_calls FROM usage WHERE day = ?", (self.day(),)
        ).fetchone()
        return int(row[0]) if row else 0

    def remaining(self) -> int:
        return max(self.limit - self.used_today(), 0)

    def reserve(self, tokens: int) -> str:
        """Charge an estimate before one HTTP call, or refuse it. Returns the day charged."""
        day = self.day()
        self.conn.execute("BEGIN IMMEDIATE")
        try:
            row = self.conn.execute("SELECT tokens FROM usage WHERE day = ?", (day,)).fetchone()
            used = int(row[0]) if row else 0
            if used + tokens > self.limit:
                raise JudgeBudgetExceeded(
                    f"Daily judge token budget reached: {used:,} of {self.limit:,} tokens used on "
                    f"{day} (UTC; Groq's limit is {GROQ_DAILY_TOKEN_LIMIT:,}), and the next call "
                    f"may need {tokens:,}. Judge replies are cached: run again tomorrow (UTC)."
                )
            self.conn.execute(
                "INSERT INTO usage (day, tokens, http_calls) VALUES (?, ?, 1)"
                " ON CONFLICT (day) DO UPDATE"
                " SET tokens = tokens + excluded.tokens, http_calls = http_calls + 1",
                (day, tokens),
            )
        except BaseException:
            self.conn.execute("ROLLBACK")
            raise
        self.conn.execute("COMMIT")
        return day

    def settle(self, day: str, estimate: int, actual: int) -> None:
        """Replace the reserved estimate with the tokens Groq reported for that call."""
        self.conn.execute(
            "UPDATE usage SET tokens = max(tokens + ?, 0) WHERE day = ?", (actual - estimate, day)
        )

    def close(self) -> None:
        self.conn.close()


class TokenPacer:
    """Keeps the tokens sent in any 60 s window under `per_minute` by waiting."""

    def __init__(
        self,
        per_minute: int = TOKENS_PER_MINUTE,
        *,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self.per_minute = per_minute
        self.clock = clock
        self.sleep = sleep
        self.sent: deque[tuple[float, int]] = deque()
        self.waited_s = 0.0

    def _drop_old(self, now: float) -> None:
        while self.sent and now - self.sent[0][0] >= 60.0:
            self.sent.popleft()

    def wait_for(self, tokens: int) -> None:
        while True:
            now = self.clock()
            self._drop_old(now)
            in_window = sum(t for _, t in self.sent)
            if not self.sent or in_window + tokens <= self.per_minute:
                return
            delay = 60.0 - (now - self.sent[0][0]) + 0.1
            self.waited_s += delay
            self.sleep(delay)

    def record(self, tokens: int) -> None:
        self.sent.append((self.clock(), tokens))

    def correct_last(self, tokens: int) -> None:
        """Replace the last call's estimate with the tokens the provider reported."""
        if self.sent:
            at, _ = self.sent.pop()
            self.sent.append((at, tokens))


@dataclass(frozen=True, slots=True)
class FailedAttempt:
    attempt: int
    cause: str
    status: int | None
    delay_s: float | None


_TRY_AGAIN = re.compile(r"try again in (?:(\d+)m)?([\d.]+)s", re.I)


def _suggested_delay(response: httpx.Response, message: str) -> float | None:
    header = response.headers.get("retry-after")
    if header:
        try:
            return float(header)
        except ValueError:
            pass
    m = _TRY_AGAIN.search(message)
    if m:
        return float(m.group(1) or 0) * 60 + float(m.group(2))
    return None


def _is_daily(message: str) -> bool:
    text = message.lower()
    return "per day" in text or "(tpd)" in text or "(rpd)" in text


class GroqJudgeModel:
    def __init__(
        self,
        api_key: SecretStr | str,
        *,
        model: str,
        ledger: TokenLedger,
        max_requests_per_run: int,
        pacer: TokenPacer | None = None,
        max_output_tokens: int = JUDGE_MAX_OUTPUT_TOKENS,
        temperature: float = JUDGE_TEMPERATURE,
        reasoning_effort: str = REASONING_EFFORT,
        timeout: float = REQUEST_TIMEOUT_S,
        max_attempts: int = MAX_ATTEMPTS,
        client: httpx.Client | None = None,
        sleep: Callable[[float], None] = time.sleep,
        jitter: Callable[[], float] = random.random,
    ) -> None:
        secret = api_key if isinstance(api_key, SecretStr) else SecretStr(api_key)
        if not secret.get_secret_value().strip():
            raise ModelError("GROQ_API_KEY is empty")
        if not model.strip():
            raise ModelError("No judge model set (JUDGE_MODEL)")
        self._key = secret
        self.model = model
        self.ledger = ledger
        self.pacer = pacer or TokenPacer(sleep=sleep)
        self.max_requests_per_run = max_requests_per_run
        self.max_output_tokens = max_output_tokens
        self.temperature = temperature
        self.reasoning_effort = reasoning_effort
        self.max_attempts = max_attempts
        self.client = client or httpx.Client(timeout=timeout)
        self.sleep = sleep
        self.jitter = jitter
        self.requests_sent = 0
        self.tokens_reported = 0
        self.last_usage: dict[str, Any] = {}
        self.last_rate_headers: dict[str, str] = {}
        self.failed_attempts: list[FailedAttempt] = []

    def __repr__(self) -> str:  # never show the key
        return f"GroqJudgeModel(model={self.model!r})"

    @property
    def model_id(self) -> str:
        return self.model

    def settings_key(self) -> str:
        return settings_key(self.max_output_tokens, self.temperature, self.reasoning_effort)

    def body(self, system: str, prompt: str, schema: JsonSchema) -> dict[str, Any]:
        return {
            "model": self.model,
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": prompt},
            ],
            "temperature": self.temperature,
            "max_completion_tokens": self.max_output_tokens,
            "reasoning_effort": self.reasoning_effort,
            "response_format": {
                "type": "json_schema",
                "json_schema": {"name": "judgement", "strict": True, "schema": schema},
            },
        }

    def generate(self, system: str, prompt: str, schema: JsonSchema) -> ModelReply:
        url = f"{BASE_URL}/chat/completions"
        body = self.body(system, prompt, schema)
        estimate = estimate_tokens(system, prompt, self.max_output_tokens)
        problem = ""
        for attempt in range(1, self.max_attempts + 1):
            if self.requests_sent >= self.max_requests_per_run:
                raise ModelUnavailable(
                    f"Judge request cap reached ({self.max_requests_per_run} per run)."
                )
            self.pacer.wait_for(estimate)
            day = self.ledger.reserve(estimate)  # raises before anything is sent
            self.requests_sent += 1
            self.pacer.record(estimate)
            try:
                response = self.client.post(
                    url,
                    json=body,
                    headers={"Authorization": f"Bearer {self._key.get_secret_value()}"},
                )
            except httpx.TransportError as exc:
                problem = f"network error ({type(exc).__name__})"
                delay = self._backoff(attempt)
            else:
                self.last_rate_headers = {
                    k: v for k, v in response.headers.items() if k.lower().startswith("x-ratelimit")
                }
                if response.status_code == 200:
                    return self._parse(response, day, estimate)
                message = self._scrub(self._error_message(response))
                problem = f"HTTP {response.status_code}: {message}"
                if response.status_code == 429:
                    if _is_daily(message):
                        self._record(attempt, problem, None)
                        raise ModelUnavailable(f"Groq daily limit reached. {problem}")
                    delay = _suggested_delay(response, message) or self._backoff(attempt)
                elif response.status_code >= 500:
                    delay = _suggested_delay(response, message) or self._backoff(attempt)
                else:
                    self._record(attempt, problem, None)
                    raise ModelError(f"Groq request failed, not retried. {problem}")
            last = attempt == self.max_attempts or delay > MAX_RETRY_DELAY
            self._record(attempt, problem, None if last else delay)
            if attempt == self.max_attempts:
                break
            if delay > MAX_RETRY_DELAY:
                raise ModelUnavailable(f"Groq asked us to wait {delay:.0f}s. {problem}", delay)
            self.sleep(delay)
        raise ModelUnavailable(f"Groq failed after {self.max_attempts} attempts. {problem}")

    def _error_message(self, response: httpx.Response) -> str:
        try:
            error = response.json().get("error") or {}
        except ValueError:
            return response.text[:200]
        return str(error.get("message", "")) if isinstance(error, dict) else str(error)

    def _record(self, attempt: int, problem: str, delay: float | None) -> None:
        status = int(problem[5:8]) if problem.startswith("HTTP ") else None
        event = FailedAttempt(attempt, problem[:300], status, delay)
        self.failed_attempts.append(event)
        log.warning(json.dumps({"event": "judge_attempt_failed", **asdict(event)}))

    def _backoff(self, attempt: int) -> float:
        return float(2**attempt) * (0.75 + 0.5 * self.jitter())

    def _parse(self, response: httpx.Response, day: str, estimate: int) -> ModelReply:
        try:
            data = response.json()
        except ValueError:
            raise ModelError("Groq returned a body that is not JSON") from None
        usage = data.get("usage") or {}
        self.last_usage = usage if isinstance(usage, dict) else {}
        tokens_in = self.last_usage.get("prompt_tokens")
        tokens_out = self.last_usage.get("completion_tokens")
        total = self.last_usage.get("total_tokens")
        if isinstance(total, int):
            self.ledger.settle(day, estimate, total)
            self.pacer.correct_last(total)
            self.tokens_reported += total
        choices = data.get("choices") or []
        text, finish = "", None
        if choices and isinstance(choices[0], dict):
            finish = choices[0].get("finish_reason")
            message = choices[0].get("message") or {}
            text = str(message.get("content") or "")  # reasoning is a separate field
        return ModelReply(
            text=text,
            model=str(data.get("model") or self.model),
            tokens_in=tokens_in if isinstance(tokens_in, int) else None,
            tokens_out=tokens_out if isinstance(tokens_out, int) else None,
            finish_reason=finish,
        )

    def _scrub(self, text: str) -> str:
        key = self._key.get_secret_value()
        return text.replace(key, "***") if key else text
