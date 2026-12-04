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

## D-014: PDF parser = pypdf (not pdfplumber) (2026-12-04)
Measured with `scripts/compare_pdf_parsers.py` on 5 real NTSB PDFs (55 pages) in `data/raw/samples/`:

| Metric (5 files total) | pypdf 7.2.0 | pdfplumber 0.11.11 |
|---|---|---|
| Words extracted | 16,023 | 16,023 |
| Words found by only one library | 0 | 0 |
| Non-whitespace characters | 88,133 | 88,133 |
| Blank lines (paragraph breaks) | 692 | 0 |
| "Page N of M" header position | top of page (55/55) | bottom of page (55/55) |
| Lines ending in "-" | 10 | 10 |
| Extraction time | ~0.5 s | ~1.85 s |

- **Why pypdf:** the text content is identical, so the choice is about layout and cost. pypdf keeps paragraph breaks (useful for chunking), is ~3.7x faster, and pdfplumber adds three more packages (pdfminer.six, pypdfium2, Pillow). On a two-column table (page 10 of ANC21LA073) pdfplumber merged the label "Additional Participating Persons:" with a value from the next column; pypdf kept the label together.
- **Trade-off:** pypdf output has whitespace-only lines and trailing spaces (the cleaner removes them). Both libraries split some two-column table cells (e.g. "Airframe Total Time ... accident"); neither is perfect on tables.
- pdfplumber stays a **dev-only** dependency so the comparison can be re-run.
- Encrypted NTSB PDFs open with an empty password; this needs `cryptography`. Password-protected PDFs are rejected with a clear message.
- **Scanned-PDF check:** fewer than 200 non-whitespace characters per page on average means "no text" (422 later). Real reports measured ~1,600 per page. 200 is a chosen default, not tuned.
- Test PDFs are built by a ~50-line helper in `backend/tests/unit/pdf_fixtures.py` (raw PDF bytes, one standard font). **No new library was added.** Encryption in tests uses pypdf (BSD-3-Clause).
- No Unicode normalization: the only non-ASCII characters found were curly quotes, dashes, "…" and "°" (no ligatures), and citations must later match the text exactly.

## D-015: Cleaning rules (2026-12-04)
Measured with `scripts/audit_cleaning.py`, which prints every removed line.

1. Only the first 3 and last 3 **non-blank** lines of a page can be removed. (pypdf puts ~5 whitespace-only lines above the header, so raw line positions would miss it.)
2. Edge line starting with `Page N of M` is removed. Needed because page 1 says `Page 1 of 10` while later pages say `Page 2 of 10 ANC21LA073`.
3. Edge line whose digit-normalized form appears at the edge of >= half the pages (and >= 3 pages) is removed. Documents with fewer than 3 pages skip this rule.
4. Whitespace is cleaned **inside** lines only; line breaks are kept for the chunker. Runs of blank lines become one blank line.
5. Hyphens at line ends are **not** changed. All 10 found in the 5 PDFs were real hyphens: `grass-covered`, `second-class`, `south-southeast`, `surveillance-broadcast`, `401-07`, `A-99-61`, `A-89-135`, `A-15-029`, `ft-per-minute`, `semi-circular`. Removing the hyphen would have broken 10 out of 10.
- **Result on the 5 PDFs:** 55 lines removed, exactly the 55 `Page N of M` headers (one per page). Rule 3 removed nothing extra on these files; it is a safety net for other report layouts.
- **Known limits (pinned by tests):** a real sentence that repeats at a page edge on >= half the pages is removed as a header, and edge lines that differ only in their numbers ("Climbed to 1,000 ft." vs "2,000 ft.") count as the same line. Every removal is listed in `CleanResult.removed` so it can be audited.

## D-016: Parser hardening and page limit (2026-12-05)
- `.md`/`.txt` must be UTF-8 (a byte-order mark is allowed). Other encodings and empty/whitespace-only files raise `ParseError` with a plain message instead of crashing.
- `parse_pdf(max_pages=200)`: the page count is checked **before** text extraction, so a huge PDF is rejected cheaply. 200 is a default (real reports are 9-16 pages); final upload limits are set in Phase 9.
- **Known limit:** the scanned-PDF check uses the **document average** (200 non-whitespace chars per page). A mostly scanned PDF with one text-heavy page can pass, and its scanned pages become empty pages. A per-page check is possible later if this shows up in real uploads.

## D-017: Chunks never join lines; reflow is a derived view (2026-12-05)
- **Decision (owner):** chunk text is always an exact slice of the cleaned page text, line breaks included. This makes "chunk text is in its page" an exact check and avoids the hyphen problem in stored data.
- `reflow(text)` (display and prompts only): single line breaks become spaces, blank lines stay paragraph breaks. A line ending in a hyphen right after a letter/digit is joined **without** a space (`twin-` + `engine` -> `twin-engine`), because all 10 measured line-end hyphens were real (D-015).
- `normalize_ws(text)`: collapses all whitespace to single spaces, for the citation check.
- **Rule for Phase 5:** the citation check must apply the same view the prompt showed, i.e. compare `normalize_ws(quote)` against `normalize_ws(reflow(chunk))`. Using `normalize_ws(chunk)` alone would reject a correct quote like "twin-engine" (pinned by a test).

## D-018: Section headings and chunking presets (2026-12-05)
Measured on the 5 sample PDFs with throwaway counting scripts and `scripts/measure_chunks.py` (local only; the PDFs are git-ignored).

**Headings**
- **Rule 1, template headings:** the whole line equals one of 18 known NTSB template headings (optional ` (A1)`/` (A2)` suffix). **No blank-line condition.** Counts on the 5 PDFs: 69 exact matches; with a blank line required before AND after only 17 survived; with a blank line before only, 62 (it lost `Analysis` in all 5 reports). Template headings are usually followed directly by text, so the owner chose exact match with no blank-line rule.
- Every template heading matched once per report, twice in the two-aircraft report CEN23FA333 ((A1)/(A2)), with one exception: `Pilot Information` matches twice in ANC10FA064, which involves only one aircraft. Both are real headings: one is a sub-heading in the old narrative right after `PERSONNEL INFORMATION`, the other is the template table on page 8.
- **Rule 2, ALL-CAPS narrative headings:** all letters uppercase, >= 4 letters, <= 6 words, no digits, AND a blank line or page edge before and after. Found 10 distinct headings (e.g. `PERSONNEL INFORMATION`, `SEARCH & RESCUE`). The blank-line condition rejects the 4 uppercase fragments seen (`ENTERPRISES LLC`, `(35ME)`, `WI (A2)`, `/ N/A`).
- **Rule 3:** Markdown `#` headings, only for Markdown/text uploads.
- Short lines are NOT headings by default: pypdf output has 38 short lowercase fragment lines and many table labels (`Held:`, `Persons:`).
- **Two headings in a row are legal.** In ANC10FA064, `PERSONNEL INFORMATION` is directly followed by `Pilot Information`; the first section is empty and produces no chunk (pinned by a test).
- **Known limit:** the heading list comes from 5 reports. An unknown heading (e.g. `ADS-B / Capstone Technology` in ANC15FA032) is treated as body text, and its text stays in the previous section. On the samples this produced one 27-character chunk.

**Chunking**
- Split by section first (a chunk never crosses a section), then pack whole paragraphs up to `max_chars`, then whole lines, and split inside a line (at a space) only when one line is longer than `max_chars`.
- Chunks may cross a page break, because paragraphs continue across pages. Each chunk keeps `spans` (page, start, end); `page_start`/`page_end` are the first/last span's pages, and the text is the span slices joined by `"\n"`.
- Presets, sizes in characters (paragraphs measured: median 292, p90 821; sections: median 712, p75 1,621):

| Preset | max / overlap | Chunks (5 PDFs) | Size min / median / p90 / max | Under 100 chars | With overlap | Cross-page |
|---|---|---|---|---|---|---|
| small | 800 / 100 | 192 | 27 / 610 / 768 / 798 | 2 | 92 (48%) | 25 |
| large | 2,000 / 200 | 109 | 75 / 790 / 1,960 / 1,998 | 1 | 30 (28%) | 26 |

- On all 5 PDFs and both presets: every chunk is an exact slice and 0 body characters are lost.
- **Overlap is not rare and not tuned.** Lines are short (~80-100 chars), so one or two whole lines usually fit: 48% of small and 28% of large chunks start with repeated text (median 78 / 163 chars). The overlap values are defaults, not a tuned setting. Overlap creates **near-duplicate text** in neighbouring chunks, which retrieval must handle later (e.g. avoid showing two overlapping chunks as separate evidence).
- Which preset is better is decided by the Phase 6 evaluation, not here.
- **Searchability of headings (to implement in Step 4/5, not now):** heading text is NOT in the stored chunk text (keeps the exact-slice rule). The text sent to the embedder and the text used for full-text search (`tsv`) should include the section name and the accident number (e.g. `ANC21LA073 | Probable Cause and Findings`), so a question like "what was the probable cause" can still match. The stored `text` stays exact.
