"""The answer-model probe logic on httpx.MockTransport (no network, no real key)."""

import json

import httpx
import pytest
from pydantic import SecretStr

from app.embedding.budget import DailyBudget
from app.generation.gemini import GeminiAnswerModel
from app.generation.model import ModelError
from app.generation.probe import PROBE_TEXT, list_models, probe

KEY = "test-key-NOT-REAL-789"


def test_list_models_filters_flash_lite_with_generate_and_follows_pages() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if "pageToken" not in request.url.params:
            return httpx.Response(
                200,
                json={
                    "models": [
                        {
                            "name": "models/gemini-3.5-flash-lite",
                            "displayName": "3.5 FL",
                            "supportedGenerationMethods": ["generateContent"],
                            "inputTokenLimit": 10,
                        },
                        {
                            "name": "models/gemini-embedding-001",
                            "supportedGenerationMethods": ["embedContent"],
                        },
                    ],
                    "nextPageToken": "p2",
                },
            )
        return httpx.Response(
            200,
            json={
                "models": [
                    {
                        "name": "models/gemini-3.1-flash-lite",
                        "supportedGenerationMethods": ["generateContent"],
                    },
                    {
                        "name": "models/gemini-x-flash-lite-tts",
                        "supportedGenerationMethods": ["bidi"],
                    },
                ]
            },
        )

    client = httpx.Client(transport=httpx.MockTransport(handler))
    models = list_models(client, SecretStr(KEY))
    assert [m.name for m in models] == ["gemini-3.1-flash-lite", "gemini-3.5-flash-lite"]
    assert models[1].input_token_limit == 10
    assert len(seen) == 2 and all(r.headers["x-goog-api-key"] == KEY for r in seen)
    assert all(KEY not in str(r.url) for r in seen)


def test_list_models_error_is_scrubbed() -> None:
    client = httpx.Client(
        transport=httpx.MockTransport(
            lambda r: httpx.Response(403, json={"error": {"message": f"bad key {KEY}"}})
        )
    )
    with pytest.raises(ModelError) as info:
        list_models(client, SecretStr(KEY))
    assert KEY not in str(info.value) and "HTTP 403" in str(info.value)


def model_replying(response: httpx.Response) -> GeminiAnswerModel:
    return GeminiAnswerModel(
        KEY,
        model="m",
        budget=DailyBudget(None),
        max_requests_per_run=1,
        client=httpx.Client(transport=httpx.MockTransport(lambda r: response)),
    )


def gemini_text(text: str) -> httpx.Response:
    return httpx.Response(200, json={"candidates": [{"content": {"parts": [{"text": text}]}}]})


def test_probe_passes_a_correctly_quoted_reply() -> None:
    quote = "the engine lost total power during the initial climb after takeoff"
    reply = {
        "answerable": True,
        "claims": [
            {
                "text": "The engine lost power in the climb.",
                "citations": [{"source": "S1", "quote": quote}],
            }
        ],
    }
    assert quote in " ".join(PROBE_TEXT.split())
    result = probe(model_replying(gemini_text(json.dumps(reply))))
    assert not result.refused and result.citations[0].quote == quote


def test_probe_reports_a_bad_reply_as_a_refusal_and_a_400_as_rejected() -> None:
    assert probe(model_replying(gemini_text("not json"))).refusal_reason == "invalid_output"
    rejected = httpx.Response(400, json={"error": {"message": "Unknown name responseJsonSchema"}})
    with pytest.raises(ModelError, match="responseJsonSchema"):
        probe(model_replying(rejected))
