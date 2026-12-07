"""Polite, resumable PDF downloads from CAROL (D-026). Runs only on the owner's Mac.

- robots.txt is read first: 404 = allowed, a Disallow for our path or any
  other error stops the run (we never assume).
- One request every 15 to 20 s (15 s plus up to 5 s of random extra; D-028).
- 429, 5xx and network errors are retried 4 times, waiting 5/10/20/40 s or
  the server's Retry-After (above 300 s: stop). Other 4xx (e.g. 404) are not
  retried: the candidate is rejected with the reason.
- Only a body that starts with %PDF- is saved, via a .part file then a
  rename, so a half-written file never looks finished. A file already on
  disk is never downloaded again.
- At most `max_files` new files per run, and at most `max_requests` HTTP requests
  (every request counts: robots.txt, retries and failures).
Tests use httpx.MockTransport; the test network guard blocks anything else.
"""

from __future__ import annotations

import random
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit
from urllib.robotparser import RobotFileParser

import httpx

from app.corpus.carol import Candidate

USER_AGENT = "ntsb-report-qa/0.1 (portfolio research; +https://github.com/sifat5398/ntsb-report-qa)"
DELAY_S = 15.0  # D-028: slower after the 403 pattern (was 5 s)
JITTER_S = 5.0
BACKOFF_S = (5.0, 10.0, 20.0, 40.0)  # 4 retries
MAX_RETRY_AFTER_S = 300.0
MAX_FILES_PER_RUN = 20
MAX_BYTES = 50 * 1024 * 1024
PDF_MAGIC = b"%PDF-"
TIMEOUT_S = 60.0


class DownloadStop(RuntimeError):
    """Stop the whole run (robots.txt says no, or the server asks us to wait too long)."""


class RequestCapReached(DownloadStop):
    """The run has sent --max-requests HTTP requests: stop, run again later."""


class DownloadFailed(RuntimeError):
    """This one file failed for good; the candidate is rejected with this reason."""


@dataclass
class DownloadResult:
    saved: list[str] = field(default_factory=list)
    already_on_disk: list[str] = field(default_factory=list)
    failed: dict[str, str] = field(default_factory=dict)  # accident number -> reason
    requests: int = 0
    hit_file_cap: bool = False
    stopped: str = ""  # why the run had to stop (robots.txt, Retry-After, request cap)


def make_client(transport: httpx.BaseTransport | None = None) -> httpx.Client:
    return httpx.Client(
        headers={"User-Agent": USER_AGENT},
        timeout=TIMEOUT_S,
        follow_redirects=True,
        transport=transport,
    )


def pdf_path(folder: Path, accident_number: str) -> Path:
    return folder / f"{accident_number}.pdf"


class Downloader:
    def __init__(
        self,
        client: httpx.Client,
        *,
        sleep: Callable[[float], None] = time.sleep,
        jitter: Callable[[], float] = random.random,
        log: Callable[[str], None] = print,
        max_requests: int | None = None,
    ) -> None:
        self.client = client
        self.sleep = sleep
        self.jitter = jitter
        self.log = log
        self.max_requests = max_requests
        self.requests = 0
        self._last_request = False
        self._robots_checked = False  # once per run, not once per download() call

    def _get(self, url: str) -> httpx.Response:
        if self.max_requests is not None and self.requests >= self.max_requests:
            raise RequestCapReached(
                f"reached --max-requests {self.max_requests}; run again later to continue"
            )
        if self._last_request:  # polite gap between any two requests
            self.sleep(DELAY_S + JITTER_S * self.jitter())
        self._last_request = True
        self.requests += 1
        return self.client.get(url)

    def check_robots(self, url: str) -> None:
        parts = urlsplit(url)
        robots_url = f"{parts.scheme}://{parts.netloc}/robots.txt"
        try:
            response = self._get(robots_url)
        except httpx.TransportError as exc:
            raise DownloadStop(
                f"robots.txt could not be read ({type(exc).__name__}); stop"
            ) from exc
        if response.status_code == 404:
            self.log("robots.txt: 404, so every path is allowed")
            return
        if response.status_code != 200:
            raise DownloadStop(f"robots.txt answered HTTP {response.status_code}; stop")
        parser = RobotFileParser()
        parser.parse(response.text.splitlines())
        if not parser.can_fetch(USER_AGENT, url):
            raise DownloadStop(f"robots.txt disallows {parts.path}; stop")
        self.log("robots.txt: our path is allowed")

    def fetch(self, url: str) -> bytes:
        """Return the PDF bytes. Raises DownloadFailed (skip this file) or DownloadStop."""
        for attempt in range(len(BACKOFF_S) + 1):
            last = attempt == len(BACKOFF_S)
            try:
                response = self._get(url)
            except httpx.TransportError as exc:
                problem = f"network error ({type(exc).__name__})"
                wait = BACKOFF_S[min(attempt, len(BACKOFF_S) - 1)]
            else:
                code = response.status_code
                if code == 200:
                    return check_pdf(response.content)
                if code != 429 and code < 500:
                    raise DownloadFailed(f"download failed: HTTP {code}")
                problem = f"HTTP {code}"
                wait = retry_after(response) or BACKOFF_S[min(attempt, len(BACKOFF_S) - 1)]
                if wait > MAX_RETRY_AFTER_S:
                    raise DownloadStop(f"the server asks us to wait {wait:.0f} s; stop for now")
            if last:
                raise DownloadFailed(f"download failed: {problem} after {attempt + 1} attempts")
            self.log(f"  {problem}; retry in {wait:.0f} s")
            self.sleep(wait)
        raise AssertionError("unreachable")

    def download(
        self, candidates: Sequence[Candidate], folder: Path, max_files: int = MAX_FILES_PER_RUN
    ) -> DownloadResult:
        result = DownloadResult()
        folder.mkdir(parents=True, exist_ok=True)
        todo = []
        for c in candidates:
            if pdf_path(folder, c.accident_number).exists():
                result.already_on_disk.append(c.accident_number)
            else:
                todo.append(c)
        try:  # a stop keeps what this call already saved or failed (a 403 stays recorded)
            if todo and not self._robots_checked:
                self.check_robots(todo[0].source_url)
                self._robots_checked = True
            for c in todo:
                if len(result.saved) + len(result.failed) >= max_files:
                    result.hit_file_cap = True
                    break
                self.log(f"{c.accident_number}: {c.source_url}")
                try:
                    data = self.fetch(c.source_url)
                except DownloadFailed as exc:
                    result.failed[c.accident_number] = str(exc)
                    self.log(f"  {exc}")
                    continue
                save(pdf_path(folder, c.accident_number), data)
                result.saved.append(c.accident_number)
                self.log(f"  saved, {len(data):,} bytes")
        except DownloadStop as exc:
            result.stopped = str(exc)
        result.requests = self.requests
        return result


def retry_after(response: httpx.Response) -> float | None:
    value = response.headers.get("Retry-After", "").strip()
    return float(value) if value.isdigit() else None


def check_pdf(data: bytes) -> bytes:
    if not data.startswith(PDF_MAGIC):
        raise DownloadFailed(f"download failed: not a PDF (starts with {data[:16]!r})")
    if len(data) > MAX_BYTES:
        raise DownloadFailed(f"download failed: {len(data):,} bytes > {MAX_BYTES:,}")
    return data


def save(path: Path, data: bytes) -> None:
    part = path.with_name(path.name + ".part")
    part.write_bytes(data)
    part.replace(path)  # atomic on the same disk: a .pdf on disk is always complete
