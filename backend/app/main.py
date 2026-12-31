"""FastAPI entry point: health check, POST /v1/ask and GET /v1/documents."""

from fastapi import FastAPI

from app import __version__
from app.api import ask, cors, documents, errors
from app.config import Settings
from app.guardrails import middleware

app = FastAPI(title="NTSB RAG", version=__version__, responses=errors.RESPONSES)
middleware.install(app)  # inside errors.install, which sets the request id
errors.install(app)
ask.install(app)
documents.install(app)
# Last, so it is outermost: replies of the inner middleware (413, 429) get its headers too.
cors.install(app, Settings().cors_allowed_origins)


@app.get("/healthz")
def healthz() -> dict[str, str]:
    """Liveness check. Also used by the keep-alive job (it will touch the DB in Phase 9)."""
    return {"status": "ok", "version": __version__}
