"""The answer-model probe (D-029): which Flash Lite models exist, and does the
chosen one accept our JSON schema? Used by scripts/answer_probe.py.

- list_models(): GET /models (lists models; NOT a generateContent request, so it
  does not use the 500/day generation quota).
- probe(): ONE generateContent request with the real system prompt, the real
  schema and one synthetic source, then the real pipeline checks on the reply.
The free-tier requests/day of a model is NOT in any API response: read it on
the AI Studio Rate Limit page (the version rule of D-029 needs >= 500/day).
"""

from __future__ import annotations

from dataclasses import dataclass
from uuid import UUID

import httpx
from pydantic import SecretStr

from app.embedding.gemini import BASE_URL, _error_info
from app.generation.answer import AnswerResult, answer_from_retrieval
from app.generation.gemini import GeminiAnswerModel
from app.generation.model import ModelError
from app.retrieval.service import RetrievalResult, RetrievedChunk

PROBE_TEXT = (
    "The pilot reported that the engine lost total power during the initial climb\n"
    "after takeoff. He landed the airplane in a field, and the left wing struck a fence."
)
PROBE_QUESTION = "What happened to the engine during the climb?"


@dataclass(frozen=True, slots=True)
class ModelInfo:
    name: str  # e.g. "gemini-3.1-flash-lite"
    display_name: str
    input_token_limit: int | None
    output_token_limit: int | None


def list_models(
    client: httpx.Client, key: SecretStr, contains: str = "flash-lite"
) -> list[ModelInfo]:
    found: list[ModelInfo] = []
    token: str | None = None
    secret = key.get_secret_value()
    while True:
        params = {"pageSize": "1000", **({"pageToken": token} if token else {})}
        r = client.get(f"{BASE_URL}/models", params=params, headers={"x-goog-api-key": secret})
        if r.status_code != 200:
            message = str(_error_info(r).get("message", "")).replace(secret, "***")
            raise ModelError(f"Listing models failed: HTTP {r.status_code}: {message}")
        data = r.json()
        for m in data.get("models", []):
            name = str(m.get("name", "")).removeprefix("models/")
            if contains in name and "generateContent" in m.get("supportedGenerationMethods", []):
                found.append(
                    ModelInfo(
                        name,
                        str(m.get("displayName", "")),
                        m.get("inputTokenLimit"),
                        m.get("outputTokenLimit"),
                    )
                )
        token = data.get("nextPageToken")
        if not token:
            return sorted(found, key=lambda m: m.name)


def probe_retrieval() -> RetrievalResult:
    chunk = RetrievedChunk(
        rank=1,
        score=1.0,
        chunk_id=UUID(int=1),
        document_id=UUID(int=2),
        title="PROBE",
        accident_number="PROBE00LA000",
        chunk_config="small",
        chunk_index=0,
        section="Analysis",
        text=PROBE_TEXT,
        page_start=1,
        page_end=1,
        spans=[{"page": 1, "start": 0, "end": len(PROBE_TEXT)}],
        similarity=None,
        vector_rank=None,
        keyword_rank=None,
        keyword_score=None,
    )
    return RetrievalResult(
        question=PROBE_QUESTION,
        strategy="hybrid",
        config="small",
        k=1,
        index="auto",
        embedding_model="none",
        chunks=[chunk],
        vector_candidates=(),
        keyword_candidates=(),
        keyword_stems=(),
        keyword_and_matches=0,
    )


def probe(model: GeminiAnswerModel) -> AnswerResult:
    """One request. Raises ModelError (e.g. HTTP 400: schema or model id rejected)
    or ModelUnavailable; otherwise returns the checked answer."""
    return answer_from_retrieval(PROBE_QUESTION, probe_retrieval(), model)
