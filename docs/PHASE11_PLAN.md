# Plan for Phase 11: "Run it locally" and the demo video

A plan only. Nothing here is built yet, apart from a short "Run it locally" section in the README, because the public page links to it.

## README section "Run it locally"

**Goal:** a developer with a fresh clone gets one real, cited answer. The heading must stay "Run it locally": a test compares it with the link on the page.

| Part | Content |
|---|---|
| 1. You need | Docker, `uv`, the Node version of `frontend/.nvmrc`, your own Gemini key |
| 2. Key | Copy `.env.example` to `backend/.env`, put the key there, and set `ANSWER_MODEL`. Never commit it |
| 3. Start | `make setup`, `make db-up` (Postgres in Docker Compose), `make migrate` |
| 4. One report | Download one PDF from its `source_url` in `data/corpus/manifest.csv` into `data/raw/`, then `make ingest` on that folder |
| 5. Ask | `make run`, then `make web-setup` and `make web-run`, and ask one question that this report answers |
| 6. Without a key | `npm run fake` shows every state of the page |
| 7. Cost | The number of embedding texts and requests, as printed by the run |

**To solve first:**
- **A fresh clone has no reports.** `scripts/download_reports.py` also needs an NTSB search export that is not in the repo, and all 24 reports need most of a day's free embedding quota. So the guide uses one report. Choose a small one, and a question whose answer we have checked.
- **Google's terms.** The guide says that the free key may send questions to Google for product improvement, and that readers in the UK, the EEA or Switzerland should read the terms for their country first.
- **Docker Compose starts only the database today.** Keep it so: the other parts run with `make`, which is also what we test.

**Done when:** every command was run in a new clone in an empty folder, with the real output in the report. This needs one small real run (about 50 embedding texts, 1 question), so it needs the owner's yes first.

## Demo video

**Goal:** show the live part that the public page cannot show. 60 to 90 seconds, screen only.

| Time | Picture | Message |
|---|---|---|
| 0-10 s | The page | What the app does, in one sentence |
| 10-40 s | A real question, the wait, the answer, a click on the NTSB link | Every statement has an exact quote |
| 40-55 s | A question that the reports do not answer | It says "I don't know" |
| 55-65 s | An instruction as a question | A safety rule stops it, but not every attack |
| 65-85 s | "How it works" | Measured on a small test, with its weak points |

- **Real run, not staged:** local app, real model. If the wait is cut, the video says so on the screen.
- **No number in the voice or on a title card,** only the page itself: old numbers in a video cannot be corrected.
- **Before recording:** new browser window, no bookmarks, no other tabs, no terminal with a key, no `.env` open. Watch the whole video once before publishing.
- **Open questions for the owner:** own voice or text on the screen, and where it lives (YouTube or a GitHub release). A large file does not go into the repo.
- **Cost:** 3 questions per take, at most 2 of them with model calls.
