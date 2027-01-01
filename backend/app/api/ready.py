"""GET /readyz: does the database answer, and does it hold the 24 reports? (D-036, step 3)

For our keep-alive job and for checks by hand. Not for the host's health check: a paused
database would then restart the app again and again. That check is /healthz.
"""

from __future__ import annotations

import logging

import psycopg
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from app.api.documents import REPORTS
from app.api.errors import error_response
from app.config import get_settings

log = logging.getLogger("ntsb.api")
CONNECT_TIMEOUT_S = 10

# A report counts when it is ready and every chunk of the searched size has a vector.
COMPLETE_REPORTS = """
SELECT count(*) FROM documents d
WHERE d.status = 'ready' AND d.content_hash = ANY(%s)
  AND (SELECT count(*) > 0 AND bool_and(c.embedding IS NOT NULL)
       FROM chunks c WHERE c.document_id = d.id AND c.chunk_config = 'small')
"""


def complete_reports(database_url: str) -> int:
    with psycopg.connect(database_url, connect_timeout=CONNECT_TIMEOUT_S) as conn:
        row = conn.execute(COMPLETE_REPORTS, (list(REPORTS),)).fetchone()
    return int(row[0]) if row else 0


def readyz(request: Request) -> JSONResponse:
    try:
        found = complete_reports(get_settings().database_url)
    except psycopg.Error as exc:
        log.warning("database not ready: %s", type(exc).__name__)  # the text names the host
        return error_response(request, 503, "unavailable", "The database does not answer.")
    if found != len(REPORTS):
        message = f"{found} of {len(REPORTS)} reports are complete."
        return error_response(request, 503, "unavailable", message)
    return JSONResponse({"status": "ok", "reports": found})


def install(app: FastAPI) -> None:
    app.add_api_route("/readyz", readyz, methods=["GET"], include_in_schema=False)
