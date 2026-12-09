"""Probe the answer model (D-029): list Flash Lite models, then test ONE of them.

    cd backend && uv run python ../scripts/answer_probe.py --list
        Lists Flash Lite models that support generateContent. 1 HTTP call to
        GET /models; this is NOT a generation request (0 of the 500/day).

    cd backend && uv run python ../scripts/answer_probe.py --model <id>
        SPENDS 1 generation request (asks first; charged to the daily request
        ledger, D-029): the real system prompt, the real JSON schema and one
        synthetic source. Then the real checks: strict JSON parse, citations,
        quote check. Not cached, so a rerun spends 1 again.

The version rule (D-029): use the newer Flash Lite only if this probe passes
AND the AI Studio Rate Limit page shows >= 500 requests/day for it on the free
tier (no API response shows that number). Otherwise use 3.1.

Exit codes: 0 = schema accepted and the reply passed every check;
1 = rejected (HTTP 400: schema or model id), the reply failed a check, or an error;
2 = cancelled, or the provider/our budget said "not now".
The API key is never printed.
"""

from __future__ import annotations

import argparse
import sys

import httpx

from app.config import get_settings
from app.generation.gemini import GeminiAnswerModel, answer_budget
from app.generation.model import ModelError, ModelUnavailable
from app.generation.probe import PROBE_QUESTION, list_models, probe

EXIT_OK, EXIT_FAILED, EXIT_STOPPED = 0, 1, 2


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--list", action="store_true", help="list Flash Lite models (0 requests)")
    group.add_argument("--model", help="the model id to probe (1 request)")
    parser.add_argument(
        "--schema-field",
        choices=["responseJsonSchema", "responseSchema"],
        default="responseJsonSchema",
    )
    parser.add_argument("--yes", action="store_true", help="do not ask before spending")
    args = parser.parse_args()

    settings = get_settings()
    key = settings.gemini_api_key
    if key is None or not key.get_secret_value().strip():
        print("GEMINI_API_KEY is not set (put it in backend/.env).")
        return EXIT_FAILED

    if args.list:
        try:
            with httpx.Client(timeout=30.0) as client:
                models = list_models(client, key)
        except (ModelError, httpx.HTTPError) as exc:
            print(f"Stopped: {exc}")
            return EXIT_FAILED
        print(f"{len(models)} Flash Lite model(s) with generateContent:")
        for m in models:
            print(
                f"  {m.name:<40} {m.display_name:<32} in {m.input_token_limit} / out "
                f"{m.output_token_limit} tokens"
            )
        print("Requests/day is not in this list: read it on the AI Studio Rate Limit page.")
        return EXIT_OK

    budget = answer_budget(settings.answer_ledger_path, settings.answer_daily_request_budget)
    print(
        f"Probe {args.model} with {args.schema_field}: 1 generation request.\n"
        f"Answer budget: {budget.used_today()} of {budget.limit} requests used today "
        f"(quota day {budget.quota_day()}, Pacific)."
    )
    if not args.yes and input("Type 'yes' to send 1 request: ").strip() != "yes":
        print("Cancelled. Nothing was sent.")
        budget.close()
        return EXIT_STOPPED
    model = GeminiAnswerModel(
        key,
        model=args.model,
        budget=budget,
        max_requests_per_run=1,
        schema_field=args.schema_field,
    )
    try:
        result = probe(model)
    except ModelUnavailable as exc:
        print(f"Stopped (not now): {exc}")
        return EXIT_STOPPED
    except ModelError as exc:
        print(f"REJECTED: {exc}")
        return EXIT_FAILED
    finally:
        print(f"HTTP calls sent: {model.requests_sent}; budget used today: {budget.used_today()}")
        budget.close()

    print(f"\nQuestion: {PROBE_QUESTION}")
    print(
        f"finish_reason: {result.finish_reason}; tokens in/out: {result.tokens_in} / "
        f"{result.tokens_out}; usage: {model.last_usage}"
    )
    if result.refused:
        print(f"Reply did NOT pass: refusal_reason = {result.refusal_reason}")
        if result.output_error:
            print(f"  parser: {result.output_error}")
        for f in result.quote_failures:
            print(f"  quote failed ({f.problem}, fuzzy {f.fuzzy_ratio}): {f.quote!r}")
        return EXIT_FAILED
    print(f"PASS: schema accepted, JSON parsed, every quote verified.\nAnswer: {result.answer}")
    for c in result.citations:
        print(f"  [{c.n}] {c.source} p.{c.page}: {c.quote!r}")
    return EXIT_OK


if __name__ == "__main__":
    sys.exit(main())
