.PHONY: setup lint format test test-int test-corpus test-held-out eval-smoke run db-up db-down migrate ingest api-types page-data page-data-check record-blocked load-reports reports-pack reports-check deploy-dump deploy-load deploy-check web-setup web-browser web-check web-run

# Install backend dependencies (needs: uv)
setup:
	cd backend && uv sync

lint:
	cd backend && uv run ruff check . && uv run ruff format --check . && uv run mypy

format:
	cd backend && uv run ruff check --fix . && uv run ruff format .

# Fast tests: no database needed
test:
	cd backend && uv run pytest

# Integration tests: need Postgres with pgvector (make db-up). They use a SEPARATE
# database ending in _test (created automatically), never the dev DB ntsb_rag.
# Override with: TEST_DATABASE_URL=postgresql://... make test-int
TEST_DATABASE_URL ?= postgresql://postgres:postgres@localhost:5432/ntsb_rag_test

test-int:
	cd backend && TEST_DATABASE_URL="$(TEST_DATABASE_URL)" uv run pytest -m integration

# Checks on the real local corpus (data/raw/, data/corpus/, data/cache/). No network.
# Fails (never skips) when those files are missing.
test-corpus:
	cd backend && uv run pytest -m corpus -s

# The CI eval job: every guard on the dev half of the adversarial set, and the dev golden
# questions on saved answers. No API key, no model call. Needs Postgres (make db-up).
eval-smoke:
	cd backend && env -u GEMINI_API_KEY -u GROQ_API_KEY TEST_DATABASE_URL="$(TEST_DATABASE_URL)" uv run pytest -m eval_smoke -s

# Format checks that must open the held-out test sets. Local only: they fail in CI.
# final_guards is the one final run (D-034, step 11): only scripts/run_guards_final.py.
test-held-out:
	cd backend && uv run pytest -m "held_out and not corpus and not final_guards"

# --no-proxy-headers: uvicorn must not take the client address from X-Forwarded-For (D-034)
run:
	cd backend && uv run uvicorn app.main:app --reload --port 8000 --no-proxy-headers --no-access-log

# Apply SQL migrations to DATABASE_URL (from backend/.env or the environment)
migrate:
	cd backend && uv run python -m app.db.migrate

# Ingest report files. Examples:
#   make ingest ARGS="../data/raw/samples --dry-run"   (no DB writes, no API calls)
#   make ingest ARGS="../data/raw/samples"             (asks before spending quota)
ingest:
	cd backend && uv run python -m app.ingestion.cli $(ARGS)

db-up:
	docker compose up -d --wait db

# Fill the empty local database with the 24 reports and their vectors (D-037). Downloads one
# file of about 3 MB from our GitHub Release and checks its sha256. No key, no model call.
#   make load-reports ARGS=/path/to/ntsb-reports-v1.tar.xz     use a file you already have
load-reports:
	cd backend && uv run python -m app.db.reports load $(ARGS)

# Owner only: make that file from data/deploy/ (run make deploy-dump first)
reports-pack:
	cd backend && uv run python -m app.db.reports pack

# Owner only: before an upload. Stops when the file is missing or wrong, or when packing
# changed the committed sha256 (then it would be a new version, not this release).
reports-check:
	@git diff --quiet HEAD -- data/corpus/dataset.json || { echo "Stopped: data/corpus/dataset.json has changes that are not committed. See docs/RELEASE.md, step 2."; exit 1; }
	cd backend && uv run python -m app.db.reports check

db-down:
	docker compose down

# After a change of the API: write the frontend's TypeScript types again (D-035)
api-types:
	cd backend && uv run python -m app.api.export_types

# The page's recorded examples and numbers, from eval/results/ (D-035, step 6)
page-data:
	cd backend && uv run python -m app.api.page_data

# The same data again from the saved files, and the quotes in the local database (make db-up)
page-data-check:
	cd backend && uv run python -m app.api.page_data --check

# Record one blocked dev question through the real app. No model call.
record-blocked:
	cd backend && uv run python -m app.api.record_blocked

# The live database (D-036, step 5). Ready, but not used: the public demo has no backend.
# They read backend/deploy.env, which is git-ignored.
#   make deploy-dump                     the 24 reports from the local database to data/deploy/
#   make deploy-load                     into the live database; asks first. No model call
#   make deploy-load ARGS=--replace      empty it first: the way back after a mistake
#   make deploy-check                    compares the live database with the dump
deploy-dump:
	cd backend && uv run python -m app.db.deploy dump

deploy-load:
	cd backend && uv run python -m app.db.deploy load $(ARGS)

deploy-check:
	cd backend && uv run python -m app.db.deploy check

# Frontend. Needs the Node version of frontend/.nvmrc: cd frontend && nvm use
web-setup:
	cd frontend && npm ci --ignore-scripts

# The browser for the end-to-end tests, about 210 MB, outside the repo. Needed once for each
# Playwright version.
web-browser:
	cd frontend && npx --no playwright install --only-shell chromium

# The same checks as the CI jobs "frontend" and "frontend-e2e" (needs web-browser once).
# The normal build comes last, so out/ never keeps the address of the fake backend.
web-check:
	cd frontend && npm run lint && npm run typecheck && npm test
	cd frontend && npm run e2e
	cd frontend && NEXT_PUBLIC_API_URL=http://localhost:8000 npm run build && npm run test:build

# The page on http://localhost:3000 (start the API with `make run` in another terminal)
web-run:
	cd frontend && npm run dev
