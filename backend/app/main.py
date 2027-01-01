"""FastAPI entry point: health checks, POST /v1/ask and GET /v1/documents."""

from fastapi import FastAPI

from app import __version__
from app.api import ask, cors, documents, errors, logs, ready, visitor
from app.config import Settings
from app.guardrails import middleware

app = FastAPI(
    title="NTSB RAG", version=__version__, responses=errors.RESPONSES, lifespan=logs.lifespan
)
middleware.install(app)  # inside errors.install, which sets the request id
errors.install(app)
ask.install(app)
documents.install(app)
ready.install(app)
visitor.install(app)  # outside the limits, which count per address
logs.install(app)  # outside errors and the limits, so a 413 and a 429 get a line too
# Last, so it is outermost: replies of the inner middleware (413, 429) get its headers too.
cors.install(app, Settings().cors_allowed_origins)


@app.get("/healthz")
def healthz() -> dict[str, str]:
    """Is the process alive? No database here: see /readyz. The page waits for this."""
    return {"status": "ok", "version": __version__}
