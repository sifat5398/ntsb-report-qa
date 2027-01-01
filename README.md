# NTSB Report Q&A (RAG with measured quality)

Ask questions about NTSB aviation accident reports. Every answer cites the exact source passage, and the app says "I don't know" when the documents do not contain the answer.

> **Status: work in progress.** The app, its safety rules and its evaluation are finished and run locally. The public demo is a static page with recorded examples. The results table and the case study come in Phase 11; until then, the measured results are in [DECISIONS.md](DECISIONS.md).

## Run it locally

> This is the short version. The full guide, from a fresh clone to your first question, comes in Phase 11.

Needs: [uv](https://docs.astral.sh/uv/), Docker (for the database), the Node version in `frontend/.nvmrc`, and for live questions your own Gemini API key. The keys go into `backend/.env` only (copy [.env.example](.env.example)); that file is git-ignored.

```bash
make setup      # install the backend
make db-up      # start Postgres + pgvector
make lint       # ruff + mypy
make test       # unit tests (no database, no key)
make test-int   # integration tests, in their own database
make run        # the API: http://localhost:8000/healthz
```

The web page: see [frontend/README.md](frontend/README.md). It also shows how to try every state of the page with a fake backend, without a key.

The report PDFs are not in this repo, so a fresh clone has no reports to ask about yet.

## Docs

- [System design](docs/DESIGN.md)
- [Decision log](DECISIONS.md)

## What the corpus leaves out

The evaluation corpus is about 25 NTSB aviation final reports, chosen by fixed rules and a fixed random seed ([D-026](DECISIONS.md)). It does **not** include:

- reports over 25 pages (most major investigations);
- data-only reports without a Probable Cause section;
- scanned reports without a text layer;
- events before 2008 or after 2025, and every mode other than aviation;
- reports the NTSB server refused to send (HTTP 403) during download. They are listed in `data/corpus/rejected.csv`. If the server's refusals were not random, the corpus is not a fully random sample ([D-028](DECISIONS.md)).

It also has **at most 5 reports in the older ALL-CAPS heading format** (target: 3 fatal, 2 non-fatal), with 20 in the current template. The plan was 10 and 15. Old-format reports turned out rarer than expected: none from 2012 on, and fewer than half of those from 2008-2011. With at most 3 reports per event year there was no room for more. This was the owner's decision after seeing the measured counts ([D-028](DECISIONS.md)).

Today 24 of 25 reports are accepted, and **4 are old-format (3 fatal, 1 non-fatal)**. Old-format non-fatal reports are rare even in 2008-2009: 4 of the 5 PDFs from the last download run were 2008-2009 non-fatal reports that measured new-format. There will be one more small download try (DCA09IA017). If it fails, the corpus stays at **24 documents with 4 old-format reports**. Results for the old format rest on 4 or 5 reports and are weak evidence.

Results measured on this corpus may not hold for the reports it leaves out.

## Golden set: who checked it

The golden set was written by Claude Code and independently checked by Claude (quotes verified against the PDFs, lists verified by keyword search over all 24 reports, 2026-12-10). No human has reviewed it.

A human review is still open. Until it is done, every evaluation result in this repo rests on gold answers that only an AI has checked ([D-030](DECISIONS.md)).

## Privacy

Answers are written by Google's Gemini API on its **free tier**. On the free tier, Google may use the prompts it receives to improve its products. A prompt contains the visitor's question and passages from the reports. **Do not type personal or confidential information into questions.** The page tells every visitor that their question is sent to Google ([D-029](DECISIONS.md)).

The app does not log questions or addresses: one line per question holds only the time, the outcome and how long it took ([D-036](DECISIONS.md)). The public demo has no question form and no backend, so it sends no question anywhere. All of the above is about running the app yourself.

## Data and licence

Reports are from the US National Transportation Safety Board. [NTSB text is not subject to copyright](https://www.ntsb.gov/about/Policies); photos and illustrations inside reports may be, so this project uses text only. Code is MIT licensed.
