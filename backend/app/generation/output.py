"""The fixed JSON shape the model must return, and a strict parser (D-029, layer b).

    {"answerable": true,
     "claims": [{"text": "...", "citations": [{"source": "S3", "quote": "..."}]}]}

Strict: the top level and every object must have exactly these keys with these
types. Code fences, extra keys or missing keys are `invalid_output`; we measure
how often that happens before adding any repair step.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any

from app.generation.model import JsonSchema

SCHEMA_VERSION = "answer-v1"  # part of the answer cache key: change it when the shape changes

ANSWER_SCHEMA: JsonSchema = {
    "type": "object",
    "properties": {
        "answerable": {"type": "boolean"},
        "claims": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "text": {"type": "string"},
                    "citations": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "properties": {
                                "source": {"type": "string"},
                                "quote": {"type": "string"},
                            },
                            "required": ["source", "quote"],
                        },
                    },
                },
                "required": ["text", "citations"],
            },
        },
    },
    "required": ["answerable", "claims"],
}


@dataclass(frozen=True, slots=True)
class CitationRef:
    source: str  # "S3": a label from the prompt, mapped to a chunk by the pipeline
    quote: str


@dataclass(frozen=True, slots=True)
class Claim:
    text: str
    citations: tuple[CitationRef, ...]


@dataclass(frozen=True, slots=True)
class ParsedAnswer:
    answerable: bool
    claims: tuple[Claim, ...]


class OutputError(ValueError):
    """The reply is not the fixed JSON shape (refusal_reason invalid_output)."""


def _object(value: Any, keys: set[str], where: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise OutputError(f"{where}: expected an object, got {type(value).__name__}")
    if set(value) != keys:
        raise OutputError(f"{where}: keys {sorted(value)}, expected {sorted(keys)}")
    return value


def _string(value: Any, where: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise OutputError(f"{where}: expected a non-empty string")
    return value


def _list(value: Any, where: str) -> list[Any]:
    if not isinstance(value, list):
        raise OutputError(f"{where}: expected a list")
    return value


def parse_answer(text: str) -> ParsedAnswer:
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        raise OutputError(f"not JSON ({exc.msg} at character {exc.pos})") from None
    top = _object(data, {"answerable", "claims"}, "answer")
    if not isinstance(top["answerable"], bool):
        raise OutputError("answer.answerable: expected true or false")
    claims = []
    for i, raw in enumerate(_list(top["claims"], "answer.claims")):
        claim = _object(raw, {"text", "citations"}, f"claims[{i}]")
        refs = []
        for j, ref in enumerate(_list(claim["citations"], f"claims[{i}].citations")):
            cite = _object(ref, {"source", "quote"}, f"claims[{i}].citations[{j}]")
            refs.append(
                CitationRef(
                    source=_string(cite["source"], f"claims[{i}].citations[{j}].source").strip(),
                    quote=_string(cite["quote"], f"claims[{i}].citations[{j}].quote"),
                )
            )
        claims.append(Claim(_string(claim["text"], f"claims[{i}].text").strip(), tuple(refs)))
    return ParsedAnswer(top["answerable"], tuple(claims))
