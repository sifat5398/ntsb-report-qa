"""Which web pages may read our API from a browser (D-035).

An origin is scheme + host + port. A browser lets a page read a reply from another origin
only when that reply names the page's origin. This is not a lock on the API: curl and other
programs ignore it.
"""

from __future__ import annotations

from collections.abc import Sequence

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

METHODS = ("GET", "POST")
# Without this list a page cannot read these headers, even from an allowed origin.
EXPOSED_HEADERS = ("Retry-After", "X-Request-ID")


def install(app: FastAPI, origins: Sequence[str]) -> None:
    """Call this LAST: the middleware added last is the outermost one, so replies made by
    the inner ones (413, 429) get the CORS headers too."""
    app.add_middleware(
        CORSMiddleware,
        allow_origins=list(origins),
        allow_credentials=False,  # no cookies
        allow_methods=list(METHODS),
        allow_headers=["Content-Type"],
        expose_headers=list(EXPOSED_HEADERS),
    )
