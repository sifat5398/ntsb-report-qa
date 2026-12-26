# CLAUDE.md: project rules for Claude Code

## What this project is
A portfolio-grade RAG app: "NTSB Report Q&A". Users upload aviation accident reports (PDF / Markdown / text) and ask questions. Answers must cite exact source passages. The app must say "I don't know" when the documents do not contain the answer. An automated evaluation suite measures retrieval and answer quality with REAL numbers.

The owner (sifat5398) is a full-stack developer from Bangladesh, building this to get a remote job with a US/UK company. He reads every step and wants to learn.

Read `docs/DESIGN.md` (system design) and `DECISIONS.md` (decision log) before big changes.

## How to work with the owner (follow strictly)
1. **Plan first.** Before writing code for a phase or a big change, give a short plan and WAIT for approval.
2. **Small steps.** After each step say: what was built, how to verify it, and what the owner should understand before moving on.
3. **Never claim something works without running it.** Show real command output.
4. **Never invent metrics, benchmarks or results.** Numbers come only from running the code.
5. **Explain in simple, clear English.** Explain any complex term the first time you use it, in one short sentence. Explain the "why" of each decision briefly.
6. **Ask when a decision depends on the owner's preference.** Otherwise pick a sensible default and say what you picked.
7. **Commit often** with Conventional Commits (`feat:`, `fix:`, `test:`, `docs:`, `chore:`, `ci:`). One idea per commit. Never commit secrets.
8. **Keep `DECISIONS.md` updated** with each key choice, why, and the trade-off.
9. **Never run `git push --force`.** The owner pushes himself.

## Tech stack (decided)
- Backend: Python 3.12, FastAPI, `uv`, `ruff`, `mypy --strict`, `pytest`
- Database: Postgres + pgvector (Supabase in production, Docker `pgvector/pgvector:pg16` locally)
- Frontend (Phase 8): Next.js + TypeScript
- Commands: `make setup`, `make lint`, `make test`, `make test-int`, `make db-up`, `make run`
- Integration tests use a REAL Postgres (never mocks) and fail loudly if `TEST_DATABASE_URL` is missing.

## Rules learned from real files and real limits
- **NTSB PDFs are AES-encrypted.** Opening them with `pypdf` needs the `cryptography` package. Add it as a dependency.
- **Do NOT use PyMuPDF** (AGPL licence, bad fit for an MIT repo). Use `pypdf`; compare with `pdfplumber` on real files and choose by measured text quality.
- **Reports contain images (photos).** Photos may be copyrighted. We use TEXT ONLY. **Never commit the PDF files.** Real PDFs live in `data/raw/` (git-ignored). Tests that need PDF text use small text fixtures we create ourselves.
- NTSB report text is public domain. Source: https://www.ntsb.gov/about/Policies
- Typical general-aviation report: 9 to 16 pages, about 20,000 characters. Each page has a "Page N of M" header.

## Free-tier limits (read from the owner's dashboards on 2026-12-03/04)
- Gemini Embedding: 100/min, 30K tokens/min, **1K/day**, and the per-minute and daily limits count **TEXTS**, every text inside a batch (measured 2026-12-07 on the Rate Limit page: RPD 261/1K for about 245 new texts). HTTP calls are counted separately (the "Total requests" chart); batching saves calls, NOT quota. Our limiter: 80 texts/min and 25K estimated tokens/min; daily budget 900 texts, kept in `data/cache/usage.sqlite`. Responses have no token counts (measured 4.2 to 4.4 chars/token; the limiter safely assumes 3). See D-020, D-025.
- Gemini 3.5 / 3.1 Flash Lite: 15 req/min, 250K tokens/min, **500 req/day** (answer model candidate).
- Groq `openai/gpt-oss-120b`: 30 req/min, **100 req/day** (corrected from 1K; source: Groq error text, 2026-12-24), 8K tokens/min, **200K tokens/day** (judge model; must be a different provider from the answer model).
- OpenRouter free models: about 50 req/day, fallback only.
- Supabase free: 500 MB DB, pauses after 1 week of inactivity.
- All model calls in evaluation must be **cached on disk** so runs are repeatable and free.
- Keys live only in environment variables or `.env` (git-ignored). Never print or commit them.

## Phases
0 use case (done: NTSB) | 1 design (done) | 2 repo + CI (done) | **3 ingestion** | 4 retrieval | 5 generation + refusal | 6 evaluation | 7 guardrails | 8 UI | 9 observability | 10 deploy | 11 README + case study | 12 interview prep

## Quality bar
Every phase ends with: tests passing, `make lint` clean, `DECISIONS.md` updated, small commits, and a short "what you should understand" note for the owner.
