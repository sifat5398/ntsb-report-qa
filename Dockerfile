# The backend for the live demo (D-036). Build from the repo root:
#   docker build -t ntsb-backend .
FROM python:3.12-slim-bookworm

COPY --from=ghcr.io/astral-sh/uv:0.11.21 /uv /usr/local/bin/uv
ENV UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never UV_COMPILE_BYTECODE=1 PYTHONUNBUFFERED=1

# The same folders as in the repo: the code finds data/ from its own place.
WORKDIR /srv/backend
COPY backend/pyproject.toml backend/uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project
COPY backend/app ./app
RUN .venv/bin/python -m compileall -q app # the user below cannot write, so do it now
COPY data/corpus/manifest.csv /srv/data/corpus/manifest.csv

# The app may write only here: the daily ledgers and the answer cache. Lost at a restart.
RUN useradd --system --uid 10001 app && mkdir /srv/data/cache && chown app /srv/data/cache
USER app

# One worker: the question limits are counted in its memory (D-034).
# --no-proxy-headers: else a client could choose its address. --no-access-log: it has addresses.
CMD ["sh", "-c", "exec .venv/bin/uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-8000} --workers 1 --no-proxy-headers --no-access-log"]
