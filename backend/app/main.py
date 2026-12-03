"""FastAPI entry point. Only a health check for now; real endpoints come in later phases."""

from fastapi import FastAPI

from app import __version__

app = FastAPI(title="NTSB RAG", version=__version__)


@app.get("/healthz")
def healthz() -> dict[str, str]:
    """Liveness check. Also used by the keep-alive job (it will touch the DB in Phase 9)."""
    return {"status": "ok", "version": __version__}
