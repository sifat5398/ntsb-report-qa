# NTSB Report Q&A (RAG with measured quality)

Ask questions about NTSB aviation accident reports. Every answer cites the exact source passage, and the app says "I don't know" when the documents do not contain the answer.

**Public demo: <https://ntsb-report-qa.lumorafluxstudio.workers.dev>** (recorded examples; live questions work when you run the app yourself).

> **Status: work in progress.** The app, its safety rules and its evaluation are finished. The results table, the case study and a demo video come next; until then, the measured results are in [DECISIONS.md](DECISIONS.md).

## Run it locally

Ask your own questions about the 24 reports, on your own computer. The only key you need is your own Gemini API key. You do not need the PDF files: one command loads the text and the search vectors.

**You need**

- [Git](https://git-scm.com/), `make`, and [Docker](https://docs.docker.com/get-started/get-docker/) (running)
- [uv](https://docs.astral.sh/uv/) for the backend. It installs the right Python by itself
- [nvm](https://github.com/nvm-sh/nvm) for the web page, which needs exactly the Node version in `frontend/.nvmrc`
- a Gemini API key from [Google AI Studio](https://aistudio.google.com/apikey)

Tested on macOS only. Ports 5432, 8000 and 3000 must be free.

**1. Get the code and install the backend**

```bash
git clone https://github.com/sifat5398/ntsb-report-qa.git
cd ntsb-report-qa
make setup
```

**2. Put your key into `backend/.env`**

```bash
cp .env.example backend/.env
```

Open `backend/.env` in an editor and replace `your-key-here` after `GEMINI_API_KEY=`. Change nothing else. Git ignores this file. Never put the key into another file, an issue or a chat.

**3. Start the database and load the reports**

```bash
make db-up          # Postgres in Docker
make load-reports   # downloads 3 MB, checks the sha256, fills the database; no key needed
```

The last line must start with `OK: 24 reports`.

**4. Start the API, and leave it running**

```bash
make run
```

<http://localhost:8000/readyz> must show `"reports":24`.

**5. Start the web page in a second terminal**

```bash
cd ntsb-report-qa/frontend
nvm install         # the Node version of this project
cd ..
make web-setup
make web-run
```

**6. Ask** on <http://localhost:3000>, for example:

> What engine RPM did the Quickie reach on its test flight, versus what the pilot expected?

Compare the answer with the first recorded example on the same page. The wording can differ; the quotes must come from the report.

**What a question costs:** usually 1 embedding text and 2 requests to the answer model. In the worst case, when Google is busy and the app tries again: 3 embedding texts and 7 Gemini requests in total. A free key has daily limits, and Google can change them. The app stops at 50 questions per day.

**What Google sees:** your question and passages from the reports. On the free tier, Google may use them to improve its products, so do not type personal information. Google has special rules for apps offered to people in the European Economic Area, Switzerland and the United Kingdom: read the [terms](https://ai.google.dev/gemini-api/terms) before you let others use your copy.

**If something does not work**

| You see | Do this |
|---|---|
| `no connection to the database` | Start Docker, then `make db-up` |
| `port is already allocated` | Another Postgres uses port 5432. Stop it first |
| `The database already has other reports` | The command never deletes anything. Use an empty database |
| `EBADENGINE` | Run `nvm use` in `frontend/` |
| "Something went wrong" or "Not available right now" on the page | Check the key in `backend/.env` and start `make run` again. Its terminal shows the reason, never your question |

**Stop it:** Ctrl+C in both terminals, then `make db-down`. The reports stay in a Docker volume; `docker compose down -v` deletes them too.

**Without a key:** everything except a real answer works. [frontend/README.md](frontend/README.md) shows how to see every state of the page with a fake backend. The checks are `make lint`, `make test` and `make test-int`.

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

Courtesy: National Transportation Safety Board.

The reports are from the US National Transportation Safety Board (NTSB). [The NTSB says](https://www.ntsb.gov/about/Policies) that text written by its staff is not subject to copyright and may be freely copied. Photos and illustrations inside reports can belong to others, so this project uses text only, and the PDF files are not in this repo. `make load-reports` loads extracted text in pieces, not the complete reports: the page links every report to its original at the NTSB. The NTSB does not endorse this project.

The code is MIT licensed.
