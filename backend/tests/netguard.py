"""Safety rules for EVERY test, unit and integration (DECISIONS.md D-025).

Loaded as a pytest plugin for every run (`-p netguard` in pyproject.toml), so
there is no way to run the tests without it.

1. No network except localhost. Any Python socket connection or DNS lookup for
   another host raises NetworkBlocked AND fails the test at teardown, even if
   the code under test catches the error (GeminiEmbedder retries network
   errors, for example). Postgres is reached by libpq (C code, not Python
   sockets) and the test database must be local anyway (D-021).
2. The real keys are never visible. GEMINI_API_KEY and GROQ_API_KEY are set to ""
   (an environment variable wins over backend/.env), so get_settings() cannot read
   them, and the daily-budget ledgers (embedding texts, answer requests, judge
   tokens) point at temporary files, never data/cache.
"""

from __future__ import annotations

import ipaddress
import socket
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest

from app.config import get_settings

LOCAL_NAMES = {"localhost", "localhost.localdomain"}


class NetworkBlocked(RuntimeError):
    """Not an OSError on purpose: httpx would turn an OSError into a retryable ConnectError."""


@dataclass
class NetworkGuard:
    attempts: list[str] = field(default_factory=list)

    def block(self, what: str) -> NetworkBlocked:
        self.attempts.append(what)
        return NetworkBlocked(f"Tests may not use the network: {what}")


def is_local_host(host: object) -> bool:
    if isinstance(host, bytes):
        host = host.decode()
    if not isinstance(host, str):
        return False
    if host.lower() in LOCAL_NAMES:
        return True
    try:
        return ipaddress.ip_address(host.split("%")[0]).is_loopback
    except ValueError:
        return False


def is_local_address(address: object) -> bool:
    if isinstance(address, str | bytes):  # AF_UNIX socket path: never leaves the machine
        return True
    return isinstance(address, tuple) and bool(address) and is_local_host(address[0])


def install(monkeypatch: pytest.MonkeyPatch) -> NetworkGuard:
    """Patch socket connect/connect_ex and DNS lookups for one test."""
    guard = NetworkGuard()
    real_connect = socket.socket.connect
    real_connect_ex = socket.socket.connect_ex
    real_getaddrinfo = socket.getaddrinfo

    def connect(self: socket.socket, address: Any) -> None:
        if not is_local_address(address):
            raise guard.block(f"connect to {address!r}")
        real_connect(self, address)

    def connect_ex(self: socket.socket, address: Any) -> int:
        if not is_local_address(address):
            raise guard.block(f"connect to {address!r}")
        return real_connect_ex(self, address)

    def getaddrinfo(host: Any, *args: Any, **kwargs: Any) -> Any:
        if host is not None and not is_local_host(host):
            raise guard.block(f"DNS lookup of {host!r}")
        return real_getaddrinfo(host, *args, **kwargs)

    monkeypatch.setattr(socket.socket, "connect", connect)
    monkeypatch.setattr(socket.socket, "connect_ex", connect_ex)
    monkeypatch.setattr(socket, "getaddrinfo", getaddrinfo)
    return guard


@pytest.fixture(autouse=True)
def network_guard(monkeypatch: pytest.MonkeyPatch) -> Iterator[NetworkGuard]:
    guard = install(monkeypatch)
    yield guard
    if guard.attempts:
        pytest.fail(f"Test tried to use the network: {guard.attempts}", pytrace=False)


@pytest.fixture(autouse=True)
def no_real_key(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[None]:
    monkeypatch.setenv("GEMINI_API_KEY", "")
    monkeypatch.setenv("GROQ_API_KEY", "")
    monkeypatch.setenv("EMBEDDING_LEDGER_PATH", str(tmp_path / "usage.sqlite"))
    monkeypatch.setenv("ANSWER_LEDGER_PATH", str(tmp_path / "answer_usage.sqlite"))
    monkeypatch.setenv("JUDGE_LEDGER_PATH", str(tmp_path / "judge_usage.sqlite"))
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()
