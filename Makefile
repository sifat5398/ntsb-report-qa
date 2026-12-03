.PHONY: setup lint format test test-int run db-up db-down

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

# Integration tests: need Postgres with pgvector. Example:
#   make db-up && TEST_DATABASE_URL=postgresql://postgres:postgres@localhost:5432/ntsb_rag make test-int
test-int:
	cd backend && uv run pytest -m integration

run:
	cd backend && uv run uvicorn app.main:app --reload --port 8000

db-up:
	docker compose up -d db

db-down:
	docker compose down
