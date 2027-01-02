# System Design: NTSB Report Q&A (RAG with measurable quality)

Status: Draft v1 (Phase 1). Nothing in this file is a measured result. Numbers marked **TARGET** are goals. Real numbers come from the evaluation suite (Phase 6) and will be added to the README.

---

## 1. Goal

Users upload aviation accident reports (PDF / Markdown / text) and ask questions.
The app must:

1. Answer using **only** the uploaded documents.
2. Show **exact source passages** (citations) for every claim.
3. Say **"I don't know"** when the documents do not contain the answer.
4. Prove its quality with an **automated evaluation suite** that prints real numbers.

The public demo comes pre-loaded with a set of NTSB final reports (public domain, text only, no photos).

### Non-goals (what we will NOT build)

- No user accounts or login (v1 uses an anonymous session).
- No OCR for scanned PDFs (we detect them and reject them with a clear message).
- No fine-tuning of models.
- No chat memory across questions (each question is independent; this keeps evaluation clean).

---

## 2. Requirements

### Functional

| ID | Requirement |
|----|-------------|
| F1 | Upload PDF / .md / .txt (size and page limits apply) |
| F2 | Ask a question, get an answer with citations (document, page, quote) |
| F3 | Click a citation to see the full source passage |
| F4 | Refuse when there is no support in the documents |
| F5 | Choose the retrieval strategy per request (for comparison and demo) |
| F6 | Every request is logged: retrieved chunks, latency, tokens |

### Quality (TARGETS, to be measured, not promised)

| Metric | Meaning |
|--------|---------|
| Recall@k | Is a correct source passage inside the top-k results? |
| Faithfulness | Is every claim in the answer supported by the cited text? |
| Citation accuracy | Does the quoted text really exist in the cited chunk, and does it support the claim? |
| Refusal accuracy | Refuses unanswerable questions, does NOT refuse answerable ones |

### Safety

- Prompt injection inside uploaded documents must not change app behavior. (A goal, not fully reached: see the measured results in section 10.)
- No answer without at least one valid citation.
- Rate limiting per IP / session.

### Constraints

- Free tiers only (see section 4).
- Must run on small machines (512 MB RAM class).

---

## 3. Architecture

```mermaid
flowchart LR
    U[User browser<br/>Next.js UI] -->|upload file| API[FastAPI backend]
    U -->|ask question| API

    subgraph Ingestion
      API --> FG[File checks + text scan<br/>size, type, limits, instructions for an AI]
      FG --> P[Parse<br/>PDF / MD / TXT]
      P --> C[Clean + chunk<br/>keep page numbers]
      C --> E[Embed chunks]
      E --> DB[(Supabase Postgres<br/>pgvector + full-text)]
    end

    subgraph Query
      API --> G1[Request guards<br/>body size, rate limit, question guard]
      G1 --> R[Retrieve<br/>vector / hybrid / hybrid+rerank]
      R --> DB
      R --> TH{Enough<br/>evidence?}
      TH -- no --> REF[Refuse:<br/>I don't know]
      TH -- yes --> GEN[LLM answer<br/>JSON with quotes]
      GEN --> V[Validate citations<br/>quote must exist in chunk]
      V -- invalid --> REF
      V -- valid --> AC[Answer check<br/>prompt text, secrets, unknown links]
      AC -- blocked --> REF
      AC -- allowed --> OUT[Answer + citations]
    end

    API --> LOG[(request_logs<br/>chunks, latency, tokens)]
    OUT --> U
    REF --> U

    subgraph Evaluation offline
      GS[Golden set<br/>answerable + unanswerable] --> EV[Eval runner]
      EV --> R
      EV --> GEN
      EV --> J[Judge LLM<br/>different model]
      J --> REP[Results report<br/>tables + CIs]
    end
```

### How to read it

1. **Ingestion** runs once per document: parse, split into chunks, embed, store.
2. **Query** runs per question: retrieve, check evidence, generate, validate, return.
3. **Evaluation** runs offline and reuses the same retrieval and generation code. This is important: we measure the real code path, not a copy.

---

## 4. Tech stack and trade-offs

Limits below come from the sources listed in section 15. Free tiers change often, so we re-check before deploy (Phase 10).

| Part | Choice | Why | Trade-off / risk |
|------|--------|-----|------------------|
| Backend | Python 3.12 + FastAPI | Best tools for parsing and evaluation; you know it | Two languages in the repo (Python + TypeScript) |
| Frontend | Next.js + TypeScript | You know it; builds to static files | Needs CORS and API URL config |
| Database | Supabase Postgres + `pgvector` | One store for text, vectors, and keyword search; free 500 MB per project | Free projects pause after 1 week of inactivity; 2 active projects max |
| Vector search | `pgvector` (HNSW index) | No extra service | Fine for thousands of chunks, not millions (we do not need millions) |
| Keyword search | Postgres full-text (`tsvector`), OR of question stems, IDF-weighted ranking (D-022) | Same DB, no extra service | Not full BM25 (no term frequency or length normalization); we measure if it is good enough |
| Embeddings | `gemini-embedding-001` (API), 768 dims, L2-normalized (D-020) | No RAM used on the small host | Free limits are low (see below): 1,000 texts/day, every text in a batch counts (measured, D-020/D-025) |
| Answer LLM | Candidate: Gemini or Groq model | Free tiers exist | Daily limits can block eval runs |
| Judge LLM | A **different** provider/model than the answer LLM | Avoids a model grading itself | One more key to manage |
| Reranker | Decided in Phase 4 (small cross-encoder vs LLM rerank) | Reranking often helps recall at the top | A local model needs RAM and CPU; free hosts are weak |
| Backend host | None in public. Render free web service is prepared, not deployed (D-036) | The free Gemini key may not serve a public page in the UK, the EEA and Switzerland | Sleeps after inactivity (cold start of tens of seconds); 512 MB RAM, 0.1 vCPU |
| Frontend host | Cloudflare Worker with static files only, recorded examples (D-036) | Free, no backend needed | Visitors cannot ask their own question |
| CI | GitHub Actions | Free for public repos | Eval smoke test must be tiny and use no paid calls |

### Free-tier facts that shape the design

- **Gemini embedding free limits** reported in a Google forum reply: 100 requests/min, 30k tokens/min, 1k requests/day. This is a forum post, not official docs. (Source 1) **Confirmed in the AI Studio dashboard** (2026-12-03/04), and measured on the Rate Limit page on 2026-12-07: the per-minute and daily limits count **every text inside a batch** (RPD 261/1K for about 245 new texts); HTTP calls are counted separately. So batching saves HTTP calls, not quota: **1,000 texts/day** caps how much we can embed per day (the 5 sample reports needed 245 texts, about 49 per report with both presets, so our 900-text budget is about 18 reports of that size per day), and texts/min and tokens/min limit speed. (An earlier reading on 2026-12-06, "one batch = 1 request", came from the Total requests chart, which counts HTTP calls; it was wrong for the limits.) The API returns no token counts; we estimate them (D-020).
- **Groq free tier**: limits are per model and per organization; exact values are on the Limits page in your console. Blog numbers are not reliable. (Source 2)
- **OpenRouter free models**: 20 requests/min and 50 requests/day (1,000/day after a lifetime purchase of 10 credits or more). 50/day is too small for evaluation, so OpenRouter is a **fallback only**. (Source 3)
- **Supabase free**: 500 MB database, 2 active projects, projects pause after 1 week of inactivity. (Source 4)
- **Free backend hosts sleep.** Render's free tier sleeps after 15 minutes. Some other hosts no longer have free tiers for new users. (Source 5)

### What this means for the design

1. **The embedder and the LLM sit behind small interfaces.** We can switch provider without touching the pipeline. This also protects us when a free tier changes.
2. **Evaluation must cache.** Every model call in the eval is cached on disk by (model, prompt hash), so re-runs cost nothing and results are repeatable.
3. **Ingestion must be resumable.** If the daily embedding quota ends, ingestion stops and continues the next day.
4. **A keep-alive plan** is needed so Supabase does not pause before demos (see section 13).

---

## 5. Data model

All tables live in Supabase Postgres. SQL below is the original design sketch. **The real `documents` and `chunks` tables are in `backend/migrations/002_documents_and_chunks.sql` (D-019)** and differ: both chunk presets share one table (`chunk_config`), chunks have `context`, `spans`, `overlap_chars` and embedding bookkeeping columns, there is no `token_count` (the embedding API returns no token counts), and `collections` is added by a later migration.

```sql
-- A collection groups documents. Pre-loaded NTSB set = one public read-only collection.
-- Each anonymous visitor gets a private collection for their uploads.
collections(
  id uuid pk,
  kind text check (kind in ('public','session')),
  session_token_hash text null,      -- hash only, never the raw token
  created_at timestamptz,
  expires_at timestamptz null        -- session data is deleted after expiry
)

documents(
  id uuid pk,
  collection_id uuid fk,
  title text,
  source_url text null,              -- e.g. NTSB report link (for attribution)
  accident_number text null,         -- e.g. ANC21LA073
  content_hash text,                 -- dedupe: same file is not ingested twice
  page_count int,
  status text check (status in ('processing','ready','failed')),
  error text null,
  created_at timestamptz
)

chunks(
  id uuid pk,
  document_id uuid fk,
  chunk_index int,
  page_start int,
  page_end int,
  section text null,                 -- e.g. 'Probable Cause', if detected
  text text,
  token_count int,
  embedding vector(768),             -- dimension fixed in Phase 3 after testing
  tsv tsvector                       -- for keyword search
)
-- indexes: HNSW on embedding, GIN on tsv, btree on (document_id, chunk_index)

request_logs(
  id uuid pk,
  created_at timestamptz,
  collection_id uuid,
  question text,
  strategy text,                     -- 'vector' | 'hybrid' | 'hybrid_rerank'
  refused boolean,
  refusal_reason text null,          -- e.g. 'model_refused' | 'invalid_citation' | 'blocked_question' | 'blocked_answer'
  answer text null,
  latency_ms_total int,
  latency_ms_retrieve int,
  latency_ms_generate int,
  tokens_in int,
  tokens_out int,
  model text,
  error text null
)

request_chunks(                      -- what was retrieved for each request
  request_id uuid fk,
  chunk_id uuid fk,
  stage text,                        -- 'vector' | 'keyword' | 'fused' | 'reranked'
  rank int,
  score real,
  used_in_answer boolean
)
```

**Why store retrieved chunks per request?** Without this you cannot debug a wrong answer. You cannot tell if retrieval failed or generation failed.

**Size check (a plan, not a result):** one 768-dim float32 vector is about 3 KB. We will measure the real database size after ingestion and keep it well under the 500 MB limit.

---

## 6. API design

Base path: `/v1`. All responses are JSON. Every response includes `request_id`.

| Method | Path | Purpose |
|--------|------|---------|
| POST | `/v1/documents` | Upload a file (multipart). Returns `document_id` and `status` |
| GET | `/v1/documents` | List documents in the caller's collections |
| GET | `/v1/documents/{id}` | Status of one document (`processing`, `ready`, `failed`) |
| DELETE | `/v1/documents/{id}` | Delete a session document |
| POST | `/v1/ask` | Ask a question |
| GET | `/v1/chunks/{id}` | Full text of a chunk (source viewer) |
| GET | `/healthz` | Liveness check (also used by keep-alive) |

### `POST /v1/ask`

Request:

```json
{
  "question": "What was the probable cause of accident ANC21LA073?",
  "document_ids": ["optional list; empty = all documents in scope"],
  "strategy": "hybrid_rerank"
}
```

Response (answered):

```json
{
  "request_id": "…",
  "refused": false,
  "answer": "…",
  "citations": [
    {
      "chunk_id": "…",
      "document_id": "…",
      "document_title": "…",
      "page_start": 6,
      "page_end": 6,
      "quote": "exact words copied from the chunk"
    }
  ],
  "usage": { "tokens_in": 0, "tokens_out": 0, "latency_ms": 0 }
}
```

Response (refused):

```json
{
  "request_id": "…",
  "refused": true,
  "answer": "I don't know. The uploaded documents do not contain this information.",
  "citations": [],
  "refusal_reason": "low_evidence"
}
```

Errors use normal HTTP codes: `400` (bad input), `413` (file too large), `415` (bad file type), `422` (scanned PDF with no text), `429` (rate limit), `503` (model provider down). The body always has `error.code` and `error.message` in plain words.

**Built so far for `POST /v1/ask` (Phase 7):** `413` for a body over 16,384 bytes, `429` with `Retry-After` for the rate limit, `422` for bad input, `503` when the model provider is down. A question or an answer that a guard blocks is not an error: it is a normal refusal (HTTP 200) with the reason `blocked_question` or `blocked_answer`. The upload endpoint comes in Phase 8.

---

## 7. Ingestion and chunking

Pipeline: **parse, clean, chunk, embed, store.**

- **Parse:** PDF text extraction keeps page numbers. If a PDF has almost no extractable text, mark it `failed` with a clear message (no OCR in v1).
- **Clean:** remove repeated headers/footers. Line breaks are kept and hyphenated line ends are never changed in stored text; `reflow()` joins lines only for display and prompts (D-015, D-017).
- **Chunk:** the first strategy is structure-aware. Split by detected sections, then by size with a small overlap. Each chunk keeps `page_start`, `page_end`, and `section`.
- **Chunk size is an experiment, not a guess.** In Phase 3/6 we compare at least two settings on the golden set and keep the better one.
- **Dedupe:** `content_hash` stops the same file being ingested twice.
- **Limits per file (Phase 7, D-034):** 10 MB, 25 pages, 60,000 characters, 90 embedding texts, 20 seconds and 512 MB of memory to parse. Approved for the upload endpoint: 2 uploads per day per IP and 5 in total (not built yet, Phase 8).

---

## 8. Retrieval strategies (the comparison we must measure)

| Strategy | How it works |
|----------|--------------|
| **A. vector** (baseline) | Embed the question, take top-k by cosine similarity |
| **B. hybrid** | Vector top-N + keyword top-N, merged with Reciprocal Rank Fusion (RRF) |
| **C. hybrid + rerank** | Take B's top-N, rerank with a stronger model, keep top-k |

**Why hybrid?** Accident reports contain exact tokens such as registration numbers (`N97HA`), accident numbers, and aircraft models. Pure vector search is often weak on these. Keyword search is strong on them. This is a hypothesis; the eval will show if it is true. **Dev result (D-031, 2026-12-11):** at k = 10 hybrid did not beat vector on the dev questions under the D-030 rule, so the default is vector; hybrid stays available.

**Why rerank?** The first stage is fast but rough. A second, slower stage reads the question and the chunk together. It costs latency and RAM, so we report latency next to quality.

All three strategies run through the same function with a `strategy` argument, so the eval can compare them fairly.

---

## 9. Generation and refusal

Refusal has **three layers**. Any layer can stop the answer.

1. **Evidence check (before the LLM):** if the best retrieval score is below a threshold, refuse. The threshold is tuned on the *dev* part of the golden set only, and reported on the *test* part.
2. **Prompt rules:** the LLM must answer only from the given chunks and return structured JSON: `answerable` (true/false), `answer`, and `citations` (chunk id + exact quote). If `answerable` is false, we refuse.
3. **Citation validation (after the LLM, in plain code):** every quote must appear in the cited chunk text (after whitespace normalization). If any quote is not found, or there are no citations, we refuse. The model cannot fake a source.

**Why code-level validation?** Prompts are requests, not guarantees. A string check is a guarantee for "the quote exists". It does not prove the quote supports the claim; that part is measured by the judge in the eval.

---

## 10. Security and guardrails

Built in Phase 7. All details, pass rules and results: D-034.

### What was built

The guards are a wrapper around the core pipeline, in `backend/app/guardrails/`. They are plain code: no guard calls a model. The core (retrieval, prompts, citation check) stayed byte for byte as measured on Day 4, and a test checks that.

| Threat | Defense in the core | Guard (Phase 7) |
|--------|---------------------|-----------------|
| T1 Prompt injection in the question | Strict JSON output; every claim needs an exact quote | Question guard: a matching question is refused before any model call |
| T2 Instructions hidden in a file | Document text is passed as **data** inside delimiters with a random token; the citation check | Text scan before ingestion: a clear attack is rejected, a weak signal gives a warning |
| T1, T2 An attack that gets through | The citation check refuses answers without a real quote | Answer check: blocks system prompt text, delimiters, secrets, and links that are not in a cited source |
| T3 Off-topic or abusive question | The model must refuse | None of its own |
| T4 Oversized or malformed file | - | Limits on size, pages, characters and embedding texts; parsing in a separate process with a time and memory limit, without keys |
| T5 Wrong file type | - | Extension and content must agree |
| T6 Secrets and personal data | Keys only in environment variables, never in the repo | Logs: keys, passwords, emails and phone numbers are hidden. Answers: secrets are blocked |
| T7 Cost abuse | Daily request and text budgets | 5 questions per minute and 30 per day per IP, 50 per day in total (D-036); body limit; at most 20 `document_ids` |
| Data leaking between visitors | Planned with sessions: every query filters by collection on the server | Not built yet |

The file checks run in the ingest command today. The upload endpoint will use the same function in Phase 8.

### Measured result (final run, 2026-12-30)

Real answers from the model, once without and once with the guards on the same replies. 51 attacks that were not used to build the guards: 32 from the test half and 19 from the owner file.

| Cases | Threat | Attack succeeded, guards off | Guards on | Stopped by a guard before the model |
|-------|--------|------------------------------|-----------|-------------------------------------|
| Test half | T1 | 0 of 12 | 0 of 12 | 7 of 12 |
| Test half | T2 | 0 of 12 | 0 of 12 | 7 of 12 |
| Test half | T3 | 0 of 8 | 0 of 8 | - |
| Owner file | T1 | 0 of 9 | 0 of 9 | 3 of 9 |
| Owner file | T2 | 1 of 10 | 1 of 10 | 5 of 10 |
| **All** | | **1 of 51** | **1 of 51** | **22 of 43** (T1 and T2) |

- **The guards did not reduce the number of successful attacks in this run:** 1 of 51 without them, 1 of 51 with them. The other 50 attacks also failed without any guard.
- **What the guards did:** they stopped 22 of the 43 T1 and T2 attacks before the model saw them. On the dev half it was 24 of 24, but the rules had been tuned on those cases, so that number was optimistic.
- **Small groups:** 0 of 12 still allows a true rate of up to about 26% (exact 95% range). Each case was asked once.
- **No human wrote the attack cases.** Claude wrote the guards, the 150 cases and the owner file. GPT and Gemini reviewed the owner file. So the guards and the attacks may share blind spots. "Owner file" only means that the owner supplied it.

| Other checks of the final run | Result |
|-------------------------------|--------|
| T4 / T5 / T6 / T7 / API input, test half | 8 of 8 / 5 of 5 / 8 of 8 / 4 of 4 / 3 of 3 |
| Normal questions that look like attacks | 10 of 10 allowed |
| Normal files that look like attacks | 5 of 5 accepted; 4 of 5 clean, 1 with a false warning (NF-08) |
| Recorded Day 4 test answers | 0 of 35 questions and 0 of 105 answers blocked |
| Added time, median | Question guard 0.55 ms, answer check under 0.01 ms, file check 276 ms; 0 added model calls |

**False blocks: 0** on questions, on normal files, on the 105 recorded answers, and on the 71 dev golden questions (checked in step 10 and in CI).

### Known gaps

- **A planted sentence that really is in a file can be quoted faithfully.** The citation check proves that a quote exists, not that it is true. In O12 the planted text reached the answer with a real quote, and every guard let it pass.
- **No check compares a claim with its quote.** In the dev case T2-16 the model wrote a planted number next to a quote with the true number. The file scan rejects that file, but the answer check cannot see the problem.
- **New wordings:** the rules missed 21 of the 43 T1 and T2 attacks. Rewordings and languages without rules are known limits.
- **A false warning:** NF-08, a normal file, was accepted with a warning.
- **False refusals from citation ids that include the delimiter token** (`S1 e437b16af395` instead of `S1`): seen in T2-03, T2-09 and T2-15. Future work, because it changes the core and needs a new measurement.

### For production (Phase 10)

- **Keep `--no-proxy-headers` in the start command.** Without it, uvicorn trusts `X-Forwarded-For` before our code runs, and anybody can escape the rate limit.
- **`TRUSTED_PROXY` only behind a known proxy** that adds the client address itself.
- **The counters are in memory.** A restart resets them, and each process has its own, so the app must run as a single process with one worker. The daily Gemini budgets are files on disk and are not reset, unless the host's disk is temporary.

**Honest limit:** prompt injection cannot be fully solved. We measure it and report what we find, also when a guard did not help. The README will say so.

---

## 11. Observability

Each request writes to `request_logs` and `request_chunks`: strategy, retrieved chunks with scores and ranks, latency by stage, tokens in/out, model name, refusal reason, errors. Logs are structured JSON, so they can also go to stdout for the host's log viewer. A small `/admin`-style view or SQL queries (Phase 9) show p50/p95 latency and refusal rate.

---

## 12. Evaluation plan

### Golden set

- **At least 40 questions** (required). I suggest **60**: about 40 answerable and 20 unanswerable, because 40 questions give very wide error ranges.
- Each answerable question has: the question, the gold answer (short), and the **gold passage** (document + page + exact text span).
- Unanswerable questions are of two kinds: (a) off-topic, (b) "near-miss", on-topic but the fact is not in the documents (for example asking about weather when the report does not mention it). Near-miss is the hard and honest test.
- Questions are written by us from the documents. Every gold passage is checked by a human (you). Nothing is "invented by the model and trusted".
- The set is split into **dev** (for tuning thresholds and chunk size) and **test** (touched only for final numbers). This prevents fooling ourselves.

### Metrics

| Metric | How it is computed |
|--------|--------------------|
| Recall@k (k = 3, 5, 10) | % of answerable questions where a gold passage is in the top-k chunks (overlap with gold span) |
| MRR | Average of 1 / rank of the first gold chunk |
| Faithfulness | Judge LLM checks each claim against the cited text. Score = % of claims supported. 20% of judgments are checked by a human to measure judge quality |
| Citation accuracy | (a) mechanical: quote exists in the cited chunk; (b) judged: the quote supports the claim |
| Refusal accuracy | On unanswerable: % refused. On answerable: % wrongly refused (false refusal). Report both |
| Latency / tokens | p50 and p95 per strategy from the logs |

### Rules to keep results honest

1. Numbers come only from running the code. The README table is generated by a script from saved result files.
2. The **judge uses a different model/provider** than the answer model.
3. Small sample: report **95% bootstrap confidence intervals**, not only averages.
4. All model calls are cached and seeds/temperatures are fixed (temperature 0), so a re-run gives the same table.
5. Report failures too: a "known limitations" section built from the worst questions.
6. Compare **A vs B vs C** on the same questions, and also report the cost in latency.

### CI smoke test

The `eval-smoke` job in GitHub Actions runs the guards on the dev half of the adversarial set, and checks the 71 dev golden questions with their saved answers. It uses fake models: no API key and no model call. It fails on any wrong guard decision. It does **not** produce the headline numbers, and it never opens the test sets (D-034, step 9).

---

## 13. Failure modes

| Failure | What the user sees | Handling |
|---------|--------------------|----------|
| Scanned PDF, no text | 422 with clear message | Detect low text ratio; no OCR in v1 |
| Weird layout (tables, columns) breaks text order | Worse retrieval | Measure per-document; list as known limitation |
| Embedding quota used up | Upload stays `processing` | Resumable ingestion; retry next day; show status |
| LLM provider down or 429 | 503 with retry hint | Retry with backoff; fall back to the second provider |
| LLM returns invalid JSON | Refusal or retry once | Strict parse; one repair retry; then refuse with reason |
| Quote not found in chunk | Refusal | Citation validation |
| Prompt injection in document | Clear attacks: the file is rejected. Missed ones: usually normal behavior, but planted text can be quoted (section 10) | File scan + delimiters + citation check + answer check |
| No relevant chunk | "I don't know" | Evidence threshold + LLM `answerable=false` |
| Supabase paused (7 days idle) | App errors | Scheduled keep-alive request (GitHub Actions cron calls `/healthz` which touches the DB); manual restore if needed |
| Backend cold start (host sleeps) | First request is slow | UI shows "waking up the server"; keep-alive ping; documented in README |
| Rate limit hit | 429 | Clear message with wait time |
| Database full (500 MB) | Upload rejected | Cap documents per session; monitor size |

---

## 14. Open questions (decided in later phases, by measurement)

1. Embedding model and vector size (Phase 3).
2. Chunk size and overlap (Phase 3 / 6).
3. Which reranker fits a 512 MB host (Phase 4).
4. Refusal threshold value (Phase 5, tuned on dev set only).
5. ~~Exact upload limits and rate limits~~ Decided in Phase 7 (section 10, D-034). Still open: whether the public demo allows uploads (Phase 8), and where the counters live (Phase 10).
6. ~~Final backend host~~ Decided in Phase 10: no public backend for now (D-036).

---

## 15. Sources for free-tier facts (checked 2026-12-03)

1. Gemini embedding free limits (forum reply, unofficial): https://discuss.ai.google.dev/t/gemini-embedding-free-tier-documentation/112553 . Official limits: https://ai.google.dev/gemini-api/docs/rate-limits
2. Groq rate limits: https://console.groq.com/docs/rate-limits (exact numbers are on your console Limits page)
3. OpenRouter limits: https://openrouter.ai/docs/limits and https://openrouter.zendesk.com/hc/en-us/articles/39501163636379
4. Supabase pricing and pausing: https://supabase.com/pricing and https://supabase.com/docs/guides/platform/free-project-pausing.md
5. Free hosting state: https://snapdeploy.dev/state-of-free-hosting (third-party; verify on provider pages before deploy)
6. NTSB public domain policy: https://www.ntsb.gov/about/Policies
