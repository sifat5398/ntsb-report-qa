"""GET /v1/documents: the reports of the demo, with links to the NTSB (D-035).

The id comes from the database. The title and the link come from the committed list
data/corpus/manifest.csv, never from the database or a request, so an uploaded file
cannot put a link on the page. The file's sha256 connects the two.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, FastAPI
from pydantic import BaseModel

from app.api.ask import get_conn
from app.corpus.manifest import MANIFEST_PATH, ManifestEntry, read_manifest
from app.ingestion.store import Conn

NTSB_LINK = re.compile(r"https://data\.ntsb\.gov/[A-Za-z0-9/_-]+")

router = APIRouter(prefix="/v1")


class DocumentOut(BaseModel):
    id: UUID
    accident_number: str
    title: str
    ntsb_url: str


class DocumentsResponse(BaseModel):
    documents: list[DocumentOut]


def load_reports(path: Path = MANIFEST_PATH) -> dict[str, ManifestEntry]:
    """The fixed list by sha256. A missing list or a link to another site stops the app."""
    entries = read_manifest(path)
    if not entries:
        raise ValueError(f"{path.name}: no reports")
    for entry in entries:
        if not NTSB_LINK.fullmatch(entry.source_url):
            raise ValueError(f"{path.name}: {entry.accident_number}: not a data.ntsb.gov link")
    return {entry.sha256: entry for entry in entries}


REPORTS = load_reports()  # at import: a bad list fails at start, not at the first request


@router.get("/documents", response_model=DocumentsResponse)
def documents(conn: Annotated[Conn, Depends(get_conn)]) -> DocumentsResponse:
    rows = conn.execute(
        "SELECT id, content_hash FROM documents WHERE status = 'ready' AND content_hash = ANY(%s)",
        (list(REPORTS),),
    ).fetchall()
    found = [(doc_id, REPORTS[content_hash]) for doc_id, content_hash in rows]
    return DocumentsResponse(
        documents=[
            DocumentOut(
                id=doc_id,
                accident_number=entry.accident_number,
                title=entry.title,
                ntsb_url=entry.source_url,
            )
            for doc_id, entry in sorted(found, key=lambda pair: pair[1].accident_number)
        ]
    )


def install(app: FastAPI) -> None:
    app.include_router(router)
