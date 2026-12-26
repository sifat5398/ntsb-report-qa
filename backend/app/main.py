"""FastAPI entry point: health check and POST /v1/ask (Phase 5). Uploads come later."""

from fastapi import FastAPI

from app import __version__
from app.api import errors
from app.api.ask import router as ask_router
from app.guardrails import middleware

app = FastAPI(title="NTSB RAG", version=__version__)
middleware.install(app)  # inside errors.install, which sets the request id
errors.install(app)
app.include_router(ask_router)


@app.get("/healthz")
def healthz() -> dict[str, str]:
    """Liveness check. Also used by the keep-alive job (it will touch the DB in Phase 9)."""
    return {"status": "ok", "version": __version__}
