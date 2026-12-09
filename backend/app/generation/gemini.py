"""Gemini Flash Lite as the answer model, over plain HTTPS (httpx) (D-029).

Same safety rules as the embedder (D-020, D-025):
- The key goes in the `x-goog-api-key` header, never in the URL, and is
  removed from every error message.
- `max_requests_per_run` is a hard cap on HTTP calls, retries included.
- Every call is charged to a daily REQUEST ledger (default 450 of Google's 500
  free requests/day) BEFORE it is sent, retries included.
- Temperature 0, at most 1,024 output tokens, a 30 s timeout per call.
- 429 (not daily), 5xx and network errors: at most 3 attempts with backoff.
  A daily-quota 429 stops at once.

The JSON schema is sent as `responseJsonSchema` (JSON Schema). Whether the
chosen model accepts it is what the probe (scripts/answer_probe.py) checks;
`schema_field="responseSchema"` is the older OpenAPI-style field.
"""

from __future__ import annotations

import json
import logging
import random
import time
from collections.abc import Callable
from dataclasses import asdict, dataclass
from typing import Any, Literal

import httpx
from pydantic import SecretStr

from app.embedding.base import DailyBudgetExceeded
from app.embedding.budget import DailyBudget
from app.embedding.gemini import BASE_URL, _error_info, _is_daily_quota, _suggested_delay
from app.generation.model import (
    MAX_OUTPUT_TOKENS,
    REQUEST_TIMEOUT_S,
    TEMPERATURE,
    JsonSchema,
    ModelError,
    ModelReply,
    ModelUnavailable,
)

GOOGLE_DAILY_REQUEST_LIMIT = 500  # Flash Lite free tier (D-009); re-read on the dashboard
DEFAULT_DAILY_REQUEST_BUDGET = 450
MAX_ATTEMPTS = 3
MAX_RETRY_DELAY = 60.0

SchemaField = Literal["responseJsonSchema", "responseSchema"]
log = logging.getLogger("ntsb.answer.gemini")


@dataclass(frozen=True, slots=True)
class FailedAttempt:
    """One HTTP call that did not return an answer (each counts toward the caps)."""

    attempt: int  # 1-based, within one generate() call
    cause: str  # "HTTP 429: ...", "HTTP 503: ...", "network error (ReadTimeout)"
    status: int | None  # None for a timeout or another network error
    delay_s: float | None  # the wait before the next attempt; None when it gave up


def answer_budget(path: Any, limit: int = DEFAULT_DAILY_REQUEST_BUDGET) -> DailyBudget:
    """The D-025 ledger class, counting answer-model requests in its own file."""
    return DailyBudget(path, limit, unit="requests", provider_limit=GOOGLE_DAILY_REQUEST_LIMIT)


class GeminiAnswerModel:
    def __init__(
        self,
        api_key: SecretStr | str,
        *,
        model: str,
        budget: DailyBudget,
        max_requests_per_run: int,
        schema_field: SchemaField = "responseJsonSchema",
        temperature: float = TEMPERATURE,
        max_output_tokens: int = MAX_OUTPUT_TOKENS,
        timeout: float = REQUEST_TIMEOUT_S,
        max_attempts: int = MAX_ATTEMPTS,
        client: httpx.Client | None = None,
        sleep: Callable[[float], None] = time.sleep,
        jitter: Callable[[], float] = random.random,
    ) -> None:
        secret = api_key if isinstance(api_key, SecretStr) else SecretStr(api_key)
        if not secret.get_secret_value().strip():
            raise ModelError("GEMINI_API_KEY is empty")
        if not model.strip():
            raise ModelError("No answer model set (ANSWER_MODEL in backend/.env)")
        self._key = secret
        self.model = model
        self.budget = budget
        self.max_requests_per_run = max_requests_per_run
        self.schema_field = schema_field
        self.temperature = temperature
        self.max_output_tokens = max_output_tokens
        self.max_attempts = max_attempts
        self.client = client or httpx.Client(timeout=timeout)
        self.sleep = sleep
        self.jitter = jitter
        self.requests_sent = 0
        self.last_finish_reason: str | None = None
        self.last_usage: dict[str, Any] = {}
        self.failed_attempts: list[FailedAttempt] = []  # every failed call of this run

    def __repr__(self) -> str:  # never show the key
        return f"GeminiAnswerModel(model={self.model!r})"

    @property
    def model_id(self) -> str:
        return self.model

    def settings_key(self) -> str:
        """Everything besides the prompt that changes the reply (part of the cache key)."""
        return (
            f"temperature={self.temperature};max_output_tokens={self.max_output_tokens};"
            f"schema_field={self.schema_field}"
        )

    def body(self, system: str, prompt: str, schema: JsonSchema) -> dict[str, Any]:
        return {
            "systemInstruction": {"parts": [{"text": system}]},
            "contents": [{"role": "user", "parts": [{"text": prompt}]}],
            "generationConfig": {
                "temperature": self.temperature,
                "maxOutputTokens": self.max_output_tokens,
                "responseMimeType": "application/json",
                self.schema_field: schema,
            },
        }

    def generate(self, system: str, prompt: str, schema: JsonSchema) -> ModelReply:
        url = f"{BASE_URL}/models/{self.model}:generateContent"
        body = self.body(system, prompt, schema)
        problem = ""
        for attempt in range(1, self.max_attempts + 1):
            if self.requests_sent >= self.max_requests_per_run:
                raise ModelUnavailable(
                    f"Answer request cap reached ({self.max_requests_per_run} per run)."
                )
            try:
                self.budget.reserve(1)  # nothing is sent when the day's budget is used
            except DailyBudgetExceeded as exc:
                wait = (self.budget.resets_at() - self.budget.now()).total_seconds()
                raise ModelUnavailable(str(exc), retry_after=max(wait, 0.0)) from None
            self.requests_sent += 1
            try:
                response = self.client.post(
                    url, json=body, headers={"x-goog-api-key": self._key.get_secret_value()}
                )
            except httpx.TransportError as exc:
                problem = f"network error ({type(exc).__name__})"
                delay = self._backoff(attempt)
            else:
                if response.status_code == 200:
                    return self._parse(response)
                error = _error_info(response)
                problem = f"HTTP {response.status_code}: {self._scrub(error.get('message', ''))}"
                if response.status_code == 429:
                    if _is_daily_quota(error):
                        self._record(attempt, problem, None)
                        raise ModelUnavailable(f"Gemini daily quota used up. {problem}")
                    delay = _suggested_delay(response, error) or self._backoff(attempt)
                elif response.status_code >= 500:
                    delay = _suggested_delay(response, error) or self._backoff(attempt)
                else:
                    self._record(attempt, problem, None)
                    raise ModelError(f"Gemini request failed, not retried. {problem}")
            last = attempt == self.max_attempts or delay > MAX_RETRY_DELAY
            self._record(attempt, problem, None if last else delay)
            if attempt == self.max_attempts:
                break
            if delay > MAX_RETRY_DELAY:
                raise ModelUnavailable(f"Gemini asked us to wait {delay:.0f}s. {problem}", delay)
            self.sleep(delay)
        raise ModelUnavailable(f"Gemini failed after {self.max_attempts} attempts. {problem}")

    def _record(self, attempt: int, problem: str, delay: float | None) -> None:
        status = int(problem[5:8]) if problem.startswith("HTTP ") else None
        event = FailedAttempt(attempt, problem[:200], status, delay)
        self.failed_attempts.append(event)
        log.warning(json.dumps({"event": "answer_attempt_failed", **asdict(event)}))

    def _backoff(self, attempt: int) -> float:
        return float(2**attempt) * (0.75 + 0.5 * self.jitter())

    def _parse(self, response: httpx.Response) -> ModelReply:
        try:
            data = response.json()
        except ValueError:
            raise ModelError("Gemini returned a body that is not JSON") from None
        usage = data.get("usageMetadata") or {}
        self.last_usage = usage if isinstance(usage, dict) else {}
        candidates = data.get("candidates") or []
        text, finish = "", None
        if candidates and isinstance(candidates[0], dict):
            first = candidates[0]
            finish = first.get("finishReason")
            parts = (first.get("content") or {}).get("parts") or []
            # Thought parts (if a model "thinks") are not the answer.
            text = "".join(
                str(p.get("text", ""))
                for p in parts
                if isinstance(p, dict) and not p.get("thought")
            )
        self.last_finish_reason = finish or (data.get("promptFeedback") or {}).get("blockReason")
        # An empty or blocked reply is returned as text; the strict parser refuses it.
        return ModelReply(
            text=text,
            model=self.model,
            tokens_in=self.last_usage.get("promptTokenCount"),
            tokens_out=self.last_usage.get("candidatesTokenCount"),
            finish_reason=self.last_finish_reason,
        )

    def _scrub(self, text: str) -> str:
        key = self._key.get_secret_value()
        return text.replace(key, "***") if key else text
