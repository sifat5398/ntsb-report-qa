"""The polite downloader against a fake server (httpx.MockTransport). No real network (D-025)."""

from collections.abc import Callable
from datetime import date
from pathlib import Path

import httpx
import pytest

from app.corpus.carol import Candidate
from app.corpus.download import (
    BACKOFF_S,
    DELAY_S,
    JITTER_S,
    USER_AGENT,
    Downloader,
    DownloadResult,
    make_client,
    pdf_path,
)

HOST = "https://carol.example.invalid"
PDF = b"%PDF-1.4\nfake report body\n%%EOF\n"
Handler = Callable[[httpx.Request], httpx.Response]


def cand(i: int) -> Candidate:
    return Candidate(
        f"TST20FA{i:03d}", i, date(2020, 1, 1), True, "t", f"{HOST}/api/{i}/pdf", False, "a"
    )


class Server:
    """Records every request and answers with the handler's responses."""

    def __init__(self, handler: Handler, robots: httpx.Response | None = None) -> None:
        self.handler = handler
        self.robots = robots or httpx.Response(404)
        self.paths: list[str] = []
        self.agents: set[str] = set()

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.paths.append(request.url.path)
        self.agents.add(request.headers["User-Agent"])
        if request.url.path == "/robots.txt":
            return self.robots
        return self.handler(request)


GAP = DELAY_S + JITTER_S * 0.5  # the fake jitter always returns 0.5


def downloader_for(
    server: Server, sleeps: list[float], max_requests: int | None = None
) -> Downloader:
    return Downloader(
        make_client(httpx.MockTransport(server)),
        sleep=sleeps.append,
        jitter=lambda: 0.5,
        log=lambda s: None,
        max_requests=max_requests,
    )


def run(
    server: Server,
    candidates: list[Candidate],
    folder: Path,
    max_files: int = 20,
    max_requests: int | None = None,
) -> tuple[DownloadResult, list[float]]:
    sleeps: list[float] = []
    downloader = downloader_for(server, sleeps, max_requests)
    return downloader.download(candidates, folder, max_files), sleeps


def test_saves_pdfs_with_a_polite_gap_and_our_user_agent(tmp_path: Path) -> None:
    server = Server(lambda r: httpx.Response(200, content=PDF))
    result, sleeps = run(server, [cand(1), cand(2)], tmp_path)
    assert server.paths == ["/robots.txt", "/api/1/pdf", "/api/2/pdf"]  # robots.txt first
    assert server.agents == {USER_AGENT} and "@" not in USER_AGENT  # no email
    assert sleeps == [GAP] * 2  # a polite gap before every request after the first
    assert pdf_path(tmp_path, "TST20FA001").read_bytes() == PDF
    assert result.saved == ["TST20FA001", "TST20FA002"]
    assert not list(tmp_path.glob("*.part"))


def test_a_file_already_on_disk_is_never_downloaded_again(tmp_path: Path) -> None:
    pdf_path(tmp_path, "TST20FA001").write_bytes(PDF)
    server = Server(lambda r: httpx.Response(200, content=PDF))
    result, _ = run(server, [cand(1)], tmp_path)
    assert server.paths == []  # not even robots.txt
    assert result.already_on_disk == ["TST20FA001"]


@pytest.mark.parametrize(
    ("robots", "message"),
    [
        (httpx.Response(200, text="User-agent: *\nDisallow: /api/\n"), "disallows /api/1/pdf"),
        (httpx.Response(500), "HTTP 500"),
        (httpx.Response(403), "HTTP 403"),
    ],
)
def test_robots_txt_that_says_no_or_fails_stops_the_run(
    tmp_path: Path, robots: httpx.Response, message: str
) -> None:
    server = Server(lambda r: httpx.Response(200, content=PDF), robots=robots)
    result, _ = run(server, [cand(1)], tmp_path)
    assert message in result.stopped
    assert server.paths == ["/robots.txt"] and not list(tmp_path.iterdir())


def test_robots_txt_that_allows_us_is_followed(tmp_path: Path) -> None:
    robots = httpx.Response(200, text="User-agent: *\nDisallow: /private/\n")
    server = Server(lambda r: httpx.Response(200, content=PDF), robots=robots)
    result, _ = run(server, [cand(1)], tmp_path)
    assert result.saved == ["TST20FA001"]


def test_429_and_5xx_are_retried_with_backoff_then_saved(tmp_path: Path) -> None:
    answers = iter([httpx.Response(429), httpx.Response(503), httpx.Response(200, content=PDF)])
    result, sleeps = run(Server(lambda r: next(answers)), [cand(1)], tmp_path)
    assert result.saved == ["TST20FA001"]
    gap = GAP
    assert sleeps == [gap, BACKOFF_S[0], gap, BACKOFF_S[1], gap]


def test_retry_after_is_obeyed_and_a_long_one_stops_the_run(tmp_path: Path) -> None:
    answers = iter(
        [httpx.Response(429, headers={"Retry-After": "30"}), httpx.Response(200, content=PDF)]
    )
    _, sleeps = run(Server(lambda r: next(answers)), [cand(1)], tmp_path)
    assert 30.0 in sleeps
    long_wait = Server(lambda r: httpx.Response(429, headers={"Retry-After": "301"}))
    result, _ = run(long_wait, [cand(2)], tmp_path)
    assert "301 s" in result.stopped and result.saved == [] and result.failed == {}


def test_after_4_retries_the_file_fails_and_the_next_one_is_tried(tmp_path: Path) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if "/1/" in request.url.path:
            raise httpx.ConnectError("refused", request=request)
        return httpx.Response(200, content=PDF)

    result, _ = run(Server(handler), [cand(1), cand(2)], tmp_path)
    assert result.failed == {
        "TST20FA001": "download failed: network error (ConnectError) after 5 attempts"
    }
    assert result.saved == ["TST20FA002"]
    assert result.requests == 1 + 5 + 1  # robots + 5 attempts + the next file


def test_a_404_is_not_retried(tmp_path: Path) -> None:
    server = Server(lambda r: httpx.Response(404))
    result, _ = run(server, [cand(1)], tmp_path)
    assert result.failed == {"TST20FA001": "download failed: HTTP 404"}
    assert server.paths == ["/robots.txt", "/api/1/pdf"]


def test_a_body_that_is_not_a_pdf_is_not_saved(tmp_path: Path) -> None:
    server = Server(lambda r: httpx.Response(200, content=b"<html>Error</html>"))
    result, _ = run(server, [cand(1)], tmp_path)
    assert result.failed["TST20FA001"].startswith("download failed: not a PDF")
    assert not list(tmp_path.iterdir())


def test_at_most_max_files_per_run(tmp_path: Path) -> None:
    server = Server(lambda r: httpx.Response(200, content=PDF))
    result, _ = run(server, [cand(i) for i in range(1, 6)], tmp_path, max_files=2)
    assert result.saved == ["TST20FA001", "TST20FA002"]
    assert result.hit_file_cap
    assert len(server.paths) == 3  # robots + 2 files


def fixed(value: float) -> Callable[[], float]:
    return lambda: value


def test_the_default_delay_is_15_to_20_seconds() -> None:
    assert (DELAY_S, DELAY_S + JITTER_S) == (15.0, 20.0)  # D-028
    server = Server(lambda r: httpx.Response(200, content=PDF))
    sleeps: list[float] = []
    for fraction in (0.0, 0.999):
        d = Downloader(
            make_client(httpx.MockTransport(server)),
            sleep=sleeps.append,
            jitter=fixed(fraction),
            log=lambda s: None,
        )
        d._get(f"{HOST}/a")  # the first request has no gap
        d._get(f"{HOST}/b")  # the second waits 15 s + jitter * 5 s
    assert len(sleeps) == 2 and all(15.0 <= s <= 20.0 for s in sleeps)


def test_max_requests_counts_robots_retries_and_failures(tmp_path: Path) -> None:
    answers = {
        "/api/1/pdf": iter([httpx.Response(404)]),  # failure: 1 request
        "/api/2/pdf": iter([httpx.Response(503), httpx.Response(200, content=PDF)]),  # retry: 2
        "/api/3/pdf": iter([httpx.Response(200, content=PDF)]),
    }
    server = Server(lambda r: next(answers[r.url.path]))
    result, _ = run(server, [cand(1), cand(2), cand(3)], tmp_path, max_requests=4)
    assert server.paths == ["/robots.txt", "/api/1/pdf", "/api/2/pdf", "/api/2/pdf"]
    assert result.requests == 4 and "--max-requests 4" in result.stopped
    assert result.failed == {"TST20FA001": "download failed: HTTP 404"}  # kept despite the stop
    assert result.saved == ["TST20FA002"]
    assert not pdf_path(tmp_path, "TST20FA003").exists()


def test_the_cap_can_stop_in_the_middle_of_retries_without_rejecting_the_file(
    tmp_path: Path,
) -> None:
    server = Server(lambda r: httpx.Response(503))
    result, _ = run(server, [cand(1)], tmp_path, max_requests=3)
    assert len(server.paths) == 3 and result.stopped
    assert result.failed == {}  # not a rejection: the next run tries it again


def test_robots_txt_is_read_once_per_run_not_once_per_call(tmp_path: Path) -> None:
    server = Server(lambda r: httpx.Response(200, content=PDF))
    d = downloader_for(server, [])
    d.download([cand(1)], tmp_path)
    d.download([cand(2)], tmp_path)
    assert server.paths == ["/robots.txt", "/api/1/pdf", "/api/2/pdf"]
