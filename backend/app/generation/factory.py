"""Build the real answer model from settings: Gemini behind the disk cache (D-029)."""

from __future__ import annotations

from app.config import Settings
from app.embedding.budget import DailyBudget
from app.generation.cache import AnswerCache, CachedAnswerModel
from app.generation.gemini import GeminiAnswerModel, answer_budget
from app.generation.model import ModelError


def gemini_answer_model(
    settings: Settings,
    cache: AnswerCache,
    *,
    max_requests: int | None = None,
    budget: DailyBudget | None = None,
) -> tuple[CachedAnswerModel, GeminiAnswerModel]:
    """Returns (the cached model to use, the raw client for its counters)."""
    key = settings.gemini_api_key
    if key is None or not key.get_secret_value().strip():
        raise ModelError("GEMINI_API_KEY is not set (put it in backend/.env).")
    if not settings.answer_model:
        raise ModelError("ANSWER_MODEL is not set (put the probed model id in backend/.env).")
    raw = GeminiAnswerModel(
        key,
        model=settings.answer_model,
        budget=budget
        or answer_budget(settings.answer_ledger_path, settings.answer_daily_request_budget),
        max_requests_per_run=(
            settings.answer_max_requests_per_run if max_requests is None else max_requests
        ),
        schema_field=settings.answer_schema_field,
    )
    return CachedAnswerModel(raw, cache, raw.settings_key()), raw
