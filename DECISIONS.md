# DECISIONS.md

A running log of key choices and trade-offs. Newest at the bottom. Each entry: what, why, trade-off.

## D-001: Use case = NTSB aviation accident reports (2026-12-03)
- **Why:** Public domain US government text, long structured PDFs (good for chunking), many natural "not in the report" questions (good for refusal tests), and unusual enough to be memorable.
- **Trade-off:** PDF quality varies, especially older reports. We will measure it and list it as a known limitation.
- **Rule:** Text only. Photos and illustrations inside reports may be copyrighted, so we do not use them.
- **Source:** https://www.ntsb.gov/about/Policies

## D-002: Backend in Python (FastAPI), frontend in Next.js (2026-12-03)
- **Why:** Evaluation, parsing, and retrieval tools are strongest in Python. Next.js is a skill you already have and deploys free.
- **Trade-off:** Two languages in one repo.

## D-003: One database for everything: Supabase Postgres + pgvector (2026-12-03)
- **Why:** Text, vectors, keyword search, and logs in one free service. Fewer moving parts.
- **Trade-off:** Free projects pause after 1 week of inactivity and have a 500 MB limit. Mitigation: keep-alive job and a cap on uploads.

## D-004: Models and embedder sit behind interfaces (2026-12-03)
- **Why:** Free tiers change. We must be able to switch provider without rewriting the pipeline.
- **Trade-off:** A little extra code.

## D-005: Judge model must differ from the answer model (2026-12-03)
- **Why:** A model grading its own answers is biased.
- **Trade-off:** Needs two providers (you have Gemini, Groq, and OpenRouter).

## D-006: OpenRouter is fallback only (2026-12-03)
- **Why:** Free models there allow 50 requests/day (1,000 after a lifetime purchase of 10 credits), which is too low for evaluation runs.

## D-007: Golden set size 60 suggested (min 40), with dev/test split (2026-12-03)
- **Why:** 40 questions give very wide error ranges. The dev/test split stops us from tuning on the questions we report.
- **Status:** Confirmed by owner on 2026-12-03 (60 questions: about 40 answerable, 20 unanswerable).

## D-008: Refusal in three layers (2026-12-03)
- Evidence threshold, then LLM `answerable` flag, then code-level citation validation.
- **Why:** Prompts are not guarantees. A string check is.
- **Trade-off:** Possible false refusals. We measure false-refusal rate next to refusal rate.

## D-009: Gemini free limits read from the owner's AI Studio dashboard (2026-12-03)
Project "ecommerce", Free tier, 28-day view. Format: requests/min, tokens/min, requests/day.
- Gemini Embedding 1 and Embedding 2: 100 / 30K / 1K
- Gemini 3.5 Flash Lite and 3.1 Flash Lite: 15 / 250K / 500
- Gemini 2.5 Flash Lite: 10 / 250K / 20
- Gemini 3.8 Flash, 3.6 Flash, 3 Flash: 5 / 250K / 20
- Gemini 3.1 Pro: 0 (not available on free)
- Gemma 4 26B and 31B: 30 / 16K / 14.4K
- **Decision:** candidate answer model = Gemini Flash Lite class (500 requests/day). Judge model = Groq (different provider). Embedding quota (1K requests/day) must be tested in Phase 3: does one batched call count as one request or one per text?
- **Why:** these are the real numbers for this account. They can change, so we re-check before deploy.

## D-010: Groq free limits read from the owner's console (2026-12-04)
Format: requests/min, requests/day, tokens/min, tokens/day (chat models only).
- openai/gpt-oss-120b: 30 / 1K / 8K / 200K
- openai/gpt-oss-20b: 30 / 1K / 8K / 200K
- qwen/qwen3.8-27b: 30 / 1K / 8K / 200K
- openai/gpt-oss-safeguard-20b: 3 / 1K / 2K / 200K
- meta-llama/llama-prompt-guard-2-22m and 86m: 30 / 14.4K / 15K / 500K (prompt-injection classifiers; candidate for Phase 7)
- allam-2-7b: 30 / 7K / 6K / 500K
- **Decision:** judge model = openai/gpt-oss-120b on Groq (different provider and family from the Gemini answer model). qwen/qwen3.8-27b is the second judge for cross-checks.
- **Constraint:** 200K tokens/day and 8K tokens/min. A full judged eval run may need 2 days and must be cached. Token cost per judge call is an estimate until measured in Phase 6.
- **Open idea:** test the Groq prompt-guard models as an input guard in Phase 7 and measure them; do not assume they work.

## D-011: Tooling = uv, ruff, mypy (strict), pytest (2026-12-04)
- **Why:** Fast setup (helps the "under 5 minutes" goal), one tool for lint and format, strict types catch bugs early.
- **Trade-off:** mypy strict needs type hints everywhere. We accept this.
- Python 3.12 is pinned (`backend/.python-version`) and used in CI.

## D-012: Integration tests run against a real Postgres, never mocks (2026-12-04)
- Local: `docker-compose.yml` with `pgvector/pgvector:pg16`. CI: the same image as a service container.
- Tests fail loudly if `TEST_DATABASE_URL` is missing, so CI cannot pass by accident.
- **What was actually verified (Phase 2):** the integration tests passed against a local Postgres 16.15 with pgvector 0.6.0 (installed from apt, not Docker). The compose file passed `docker compose config`. The pgvector Docker image and the CI workflow were NOT run in this workspace (Docker Hub is blocked here). They are verified only when you push and CI runs.
- **Known gap:** pgvector 0.6.0 locally vs the latest in the Docker image. We will not use features that need a newer version without checking.

## D-013: Commits authored as the repo owner, with Claude as co-author (2026-12-04)
- Local git identity is `sifat5398 <sifat5398@users.noreply.github.com>`. Change it with `git config user.email` before pushing if your GitHub no-reply address is different.
