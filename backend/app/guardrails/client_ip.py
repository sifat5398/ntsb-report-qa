"""The address a request is limited by (D-034, decision 10).

Default: the address of the direct connection. X-Forwarded-For is ignored, because any
client can send it. With `trusted_proxy` on, the app sits behind exactly one proxy that
APPENDS the address it saw, so only the last entry is used: everything before it came
from the client. A missing or unreadable last entry falls back to the direct address
(the proxy), so such requests share one limit instead of escaping it.

The server must not rewrite the direct address itself: run uvicorn with
--no-proxy-headers (its default trusts X-Forwarded-For from localhost).
"""

from __future__ import annotations

import ipaddress
from collections.abc import Sequence

UNKNOWN = "unknown"  # one shared limit for connections without an address


def _network(address: str) -> str | None:
    """IPv4 as is; IPv6 as its /64, because one customer usually owns a whole /64."""
    try:
        ip = ipaddress.ip_address(address.strip().split("%")[0])
    except ValueError:
        return None
    if isinstance(ip, ipaddress.IPv4Address):
        return str(ip)
    if ip.ipv4_mapped is not None:
        return str(ip.ipv4_mapped)
    return str(ipaddress.ip_network((ip, 64), strict=False))


def client_address(
    direct: str | None, forwarded_for: Sequence[str] = (), *, trusted_proxy: bool = False
) -> str:
    """`forwarded_for`: the values of all X-Forwarded-For headers, in order."""
    if trusted_proxy and forwarded_for:
        added_by_proxy = _network(forwarded_for[-1].split(",")[-1])
        if added_by_proxy is not None:
            return added_by_proxy
    if not direct:
        return UNKNOWN
    return _network(direct) or direct
