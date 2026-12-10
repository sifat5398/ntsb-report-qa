"""gemini-embedding-001 over plain HTTPS (httpx), one HTTP call per batch of texts.

Why not the google-genai SDK: we must count everything we send and control
retries ourselves. See DECISIONS.md D-020.

Quota (measured 2026-12-07, D-020): the free tier's per-minute (100) and daily
(1,000) limits count TEXTS, every text inside a batch; HTTP calls are counted
separately. So a batch saves HTTP calls, NOT quota.

Safety:
- The API key goes in the `x-goog-api-key` header, never in the URL, and is
  removed from every error message.
- `max_requests_per_run` is a hard cap on HTTP calls, retries included.
- Every call is charged to the DailyBudget (texts per quota day, kept on disk)
  BEFORE it is sent, and the RateLimiter keeps texts and tokens per minute low.
- 429 / 5xx / network errors are retried with exponential backoff and jitter,
  honouring the server's suggested delay. A daily-quota 429 stops at once.
"""

from __future__ import annotations

import random
import re
import time
from collections.abc import Callable, Sequence
from typing import Any

import httpx
from pydantic import SecretStr

from app.embedding.base import (
    DailyQuotaExceeded,
    EmbeddingError,
    RequestBudgetExceeded,
    TaskType,
    Vector,
)
from app.embedding.budget import DailyBudget
from app.embedding.ratelimit import DEFAULT_MAX_TEXTS_PER_MIN, RateLimiter, estimate_tokens

BASE_URL = "https://generativelanguage.googleapis.com/v1beta"
DEFAULT_MODEL = "gemini-embedding-001"
DEFAULT_DIMENSIONS = 768
DEFAULT_MAX_REQUESTS_PER_RUN = 50
# Every text counts toward the per-minute limit, so a batch must fit in one minute's budget.
# (Google's own maximum per batch is not documented; a rejected batch is halved.)
MAX_BATCH_TEXTS = DEFAULT_MAX_TEXTS_PER_MIN
MAX_BATCH_TOKENS = 20_000  # estimated; must stay below the 25K/min limiter budget
MAX_ATTEMPTS = 5
MAX_RETRY_DELAY = 120.0
_BATCH_TOO_LARGE = re.compile(r"batch|at most \d+|too many", re.IGNORECASE)


class GeminiEmbedder:
    def __init__(
        self,
        api_key: SecretStr | str,
        *,
        budget: DailyBudget,
        model: str = DEFAULT_MODEL,
        dimensions: int = DEFAULT_DIMENSIONS,
        max_requests_per_run: int = DEFAULT_MAX_REQUESTS_PER_RUN,
        max_batch_texts: int = MAX_BATCH_TEXTS,
        max_batch_tokens: int = MAX_BATCH_TOKENS,
        max_attempts: int = MAX_ATTEMPTS,
        client: httpx.Client | None = None,
        limiter: RateLimiter | None = None,
        sleep: Callable[[float], None] = time.sleep,
        jitter: Callable[[], float] = random.random,
    ) -> None:
        secret = api_key if isinstance(api_key, SecretStr) else SecretStr(api_key)
        if not secret.get_secret_value().strip():
            raise EmbeddingError("GEMINI_API_KEY is empty")
        self._key = secret
        self.model = model
        self.dimensions = dimensions
        self.max_requests_per_run = max_requests_per_run
        self.budget = budget
        self.max_attempts = max_attempts
        self.client = client or httpx.Client(timeout=60.0)
        self.limiter = limiter or RateLimiter()
        self.max_batch_texts = min(max_batch_texts, self.limiter.max_texts)
        self.max_batch_tokens = max_batch_tokens
        self.sleep = sleep
        self.jitter = jitter
        self.requests_sent = 0  # every HTTP call, retries included
        self.texts_sent = 0  # every text in those calls (what Google's limits count)
        self.failures: list[str] = []  # the cause of every failed attempt, key scrubbed

    def __repr__(self) -> str:  # never show the key
        return f"GeminiEmbedder(model={self.model!r}, dimensions={self.dimensions})"

    # --- public -------------------------------------------------------------

    def embed_raw(self, texts: Sequence[str], task_type: TaskType) -> list[Vector]:
        vectors: list[Vector] = []
        for batch in self._batches(texts):
            vectors.extend(self._embed_batch(batch, task_type))
        return vectors

    # --- internals ----------------------------------------------------------

    def _batches(self, texts: Sequence[str]) -> list[list[str]]:
        return plan_batches(texts, self.max_batch_texts, self.max_batch_tokens)

    def _embed_batch(self, batch: list[str], task_type: TaskType) -> list[Vector]:
        try:
            return self._send(batch, task_type)
        except _BatchTooLarge:
            if len(batch) == 1:
                raise EmbeddingError("Gemini rejected a single text as too large") from None
            self.max_batch_texts = max(1, len(batch) // 2)  # remember for later batches
            half = len(batch) // 2
            return self._embed_batch(batch[:half], task_type) + self._embed_batch(
                batch[half:], task_type
            )

    def _body(self, batch: list[str], task_type: TaskType) -> dict[str, Any]:
        return {
            "requests": [
                {
                    "model": f"models/{self.model}",
                    "content": {"parts": [{"text": text}]},
                    "taskType": task_type,
                    "outputDimensionality": self.dimensions,
                }
                for text in batch
            ]
        }

    def _send(self, batch: list[str], task_type: TaskType) -> list[Vector]:
        url = f"{BASE_URL}/models/{self.model}:batchEmbedContents"
        body = self._body(batch, task_type)
        tokens = min(sum(estimate_tokens(t) for t in batch), self.limiter.max_tokens)
        problem = ""
        for attempt in range(1, self.max_attempts + 1):
            if self.requests_sent >= self.max_requests_per_run:
                raise RequestBudgetExceeded(
                    f"Request cap reached ({self.max_requests_per_run} per run). "
                    "Progress is saved; run again later to continue."
                )
            self.budget.reserve(len(batch))  # raises DailyBudgetExceeded, nothing sent
            self.limiter.acquire(len(batch), tokens)
            self.requests_sent += 1
            self.texts_sent += len(batch)
            try:
                response = self.client.post(
                    url, json=body, headers={"x-goog-api-key": self._key.get_secret_value()}
                )
            except httpx.TransportError as exc:
                problem = f"network error ({type(exc).__name__})"
                self.failures.append(problem)
                delay = self._backoff(attempt)
            else:
                if response.status_code == 200:
                    return self._parse(response, len(batch))
                error = _error_info(response)
                message = self._scrub(error.get("message", ""))
                problem = f"HTTP {response.status_code}: {message}"
                self.failures.append(problem)
                if response.status_code == 429:
                    if _is_daily_quota(error):
                        raise DailyQuotaExceeded(f"Gemini daily quota used up. {problem}")
                    delay = _suggested_delay(response, error) or self._backoff(attempt)
                elif response.status_code >= 500:
                    delay = _suggested_delay(response, error) or self._backoff(attempt)
                elif response.status_code == 400 and _BATCH_TOO_LARGE.search(message):
                    raise _BatchTooLarge(problem)
                else:
                    raise EmbeddingError(f"Gemini request failed, not retried. {problem}")
            if attempt == self.max_attempts:
                break
            if delay > MAX_RETRY_DELAY:
                raise EmbeddingError(f"Gemini asked us to wait {delay:.0f}s; stopping. {problem}")
            self.sleep(delay)
        raise EmbeddingError(f"Gemini request failed after {self.max_attempts} attempts. {problem}")

    def _backoff(self, attempt: int) -> float:
        """2, 4, 8, 16, 32 s, each multiplied by a random factor in [0.75, 1.25)."""
        return float(2**attempt) * (0.75 + 0.5 * self.jitter())

    def _parse(self, response: httpx.Response, expected: int) -> list[Vector]:
        try:
            data = response.json()
            vectors = [[float(x) for x in item["values"]] for item in data["embeddings"]]
        except (ValueError, KeyError, TypeError) as exc:
            shape = type(exc).__name__
            raise EmbeddingError(f"Unexpected Gemini response shape ({shape})") from None
        if len(vectors) != expected:
            raise EmbeddingError(f"Gemini returned {len(vectors)} vectors for {expected} texts")
        return vectors

    def _scrub(self, text: str) -> str:
        key = self._key.get_secret_value()
        return text.replace(key, "***") if key else text


def plan_batches(
    texts: Sequence[str],
    max_texts: int = MAX_BATCH_TEXTS,
    max_tokens: int = MAX_BATCH_TOKENS,
) -> list[list[str]]:
    """Split texts into request batches: at most max_texts and max_tokens (estimated)."""
    batches: list[list[str]] = []
    current: list[str] = []
    tokens = 0
    for text in texts:
        t = estimate_tokens(text)
        if current and (len(current) >= max_texts or tokens + t > max_tokens):
            batches.append(current)
            current, tokens = [], 0
        current.append(text)
        tokens += t
    if current:
        batches.append(current)
    return batches


class _BatchTooLarge(Exception):
    pass


def _error_info(response: httpx.Response) -> dict[str, Any]:
    try:
        error = response.json().get("error", {})
    except ValueError:
        return {"message": response.text[:300]}
    return error if isinstance(error, dict) else {}


def _is_daily_quota(error: dict[str, Any]) -> bool:
    for detail in error.get("details", []) or []:
        for violation in (detail or {}).get("violations", []) or []:
            if "PerDay" in str((violation or {}).get("quotaId", "")):
                return True
    return False


def _suggested_delay(response: httpx.Response, error: dict[str, Any]) -> float | None:
    header = response.headers.get("retry-after")
    if header:
        try:
            return float(header)
        except ValueError:
            pass
    for detail in error.get("details", []) or []:
        delay = str((detail or {}).get("retryDelay", ""))
        match = re.fullmatch(r"(\d+(?:\.\d+)?)s", delay)
        if match:
            return float(match.group(1))
    return None
