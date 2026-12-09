"""The answer model behind a small interface (D-004, D-029), and a fake for tests.

`AnswerModel.generate(system, prompt, schema)` returns the model's raw text.
Parsing and every check happen in our own code (app.generation.output and the
pipeline), never trusted to the provider.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, Protocol

# Call settings (D-029): deterministic as far as the provider allows, bounded output.
TEMPERATURE = 0.0
MAX_OUTPUT_TOKENS = 1024
REQUEST_TIMEOUT_S = 30.0

JsonSchema = dict[str, Any]


@dataclass(frozen=True, slots=True)
class ModelReply:
    text: str
    model: str
    tokens_in: int | None = None  # as reported by the provider; None if not reported
    tokens_out: int | None = None
    cached: bool = False  # True when the reply came from the disk cache (no request sent)
    finish_reason: str | None = None  # e.g. STOP, MAX_TOKENS, SAFETY (provider's words)


class ModelError(Exception):
    """The provider call failed in a way retrying later will not fix (a bug or bad input)."""


class ModelUnavailable(ModelError):
    """Down, rate limited, out of quota or over our caps: try again later (HTTP 503)."""

    def __init__(self, message: str, retry_after: float | None = None) -> None:
        super().__init__(message)
        self.retry_after = retry_after


class AnswerModel(Protocol):
    @property
    def model_id(self) -> str: ...

    def generate(self, system: str, prompt: str, schema: JsonSchema) -> ModelReply: ...


Script = str | Callable[[str, str], str] | Exception


@dataclass
class FakeAnswerModel:
    """Returns scripted text: a fixed string, a function of (system, prompt), or
    raises a given exception. Records every call. Never touches the network."""

    script: Script
    model_id: str = "fake-answer-model"
    calls: list[tuple[str, str]] = field(default_factory=list)

    def generate(self, system: str, prompt: str, schema: JsonSchema) -> ModelReply:
        self.calls.append((system, prompt))
        if isinstance(self.script, Exception):
            raise self.script
        text = self.script if isinstance(self.script, str) else self.script(system, prompt)
        return ModelReply(text=text, model=self.model_id, tokens_in=len(prompt) // 4, tokens_out=0)
