.PHONY: setup lint format test test-int test-corpus run db-up db-down migrate ingest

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

# --no-proxy-headers: uvicorn must not take the client address from X-Forwarded-For (D-034)
run:
	cd backend && uv run uvicorn app.main:app --reload --port 8000 --no-proxy-headers

# Apply SQL migrations to DATABASE_URL (from backend/.env or the environment)
migrate:
	cd backend && uv run python -m app.db.migrate

# Ingest report files. Examples:
#   make ingest ARGS="../data/raw/samples --dry-run"   (no DB writes, no API calls)
#   make ingest ARGS="../data/raw/samples"             (asks before spending quota)
ingest:
	cd backend && uv run python -m app.ingestion.cli $(ARGS)

db-up:
	docker compose up -d db

db-down:
	docker compose down
