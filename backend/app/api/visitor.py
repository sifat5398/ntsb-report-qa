"""The visitor's address behind Cloudflare, for the limits per visitor (D-036, step 3).

On Render every request comes from Render's proxy, so without this all visitors would share
one limit of 5 questions per minute. Cloudflare, which stands in front of Render, puts the
visitor's address into `CF-Connecting-IP`. This layer makes it the address of the
connection, and the frozen limiter (app/guardrails/) works as before.

Used only when `CLOUDFLARE_CLIENT_IP` is on, and only when the header is there exactly once
and is a valid address. Otherwise the address of the direct connection stays.

**This is not a lock.** Render does not document the header, and whoever reaches the app
without Cloudflare, or finds that a header of their own is passed on, can invent addresses
and escape the limits PER VISITOR. What protects the quota and the money is the limit for
everybody (50 questions per day) and the spend cap at Google.
"""

from __future__ import annotations

import ipaddress

from fastapi import FastAPI
from starlette.requests import Request
from starlette.types import ASGIApp, Receive, Scope, Send

from app.config import get_settings

HEADER = "cf-connecting-ip"


def cloudflare_address(values: list[str]) -> str | None:
    """`values`: every CF-Connecting-IP header of the request."""
    if len(values) != 1:
        return None
    try:
        return str(ipaddress.ip_address(values[0].strip()))
    except ValueError:
        return None


class VisitorAddress:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http" and get_settings().cloudflare_client_ip:
            address = cloudflare_address(Request(scope).headers.getlist(HEADER))
            if address is not None:
                scope["client"] = (address, 0)
        await self.app(scope, receive, send)


def install(app: FastAPI) -> None:
    app.add_middleware(VisitorAddress)
