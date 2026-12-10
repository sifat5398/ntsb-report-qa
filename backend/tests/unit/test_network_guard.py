"""The test-suite guard (tests/netguard.py, loaded with `-p netguard`, D-025).

Only addresses that cannot reach a real service are used, so even with the
guard removed (the mutation check) no request can reach Google:
192.0.2.1 is TEST-NET-1 (RFC 5737, never routed) and `.invalid` never resolves
(RFC 2606).
"""

import socket
from pathlib import Path

import httpx
import pytest
from netguard import NetworkBlocked, NetworkGuard

from app.config import DEFAULT_LEDGER_PATH, Settings, get_settings
from app.embedding import gemini
from app.embedding.base import EmbeddingError
from app.embedding.budget import DailyBudget
from app.embedding.gemini import GeminiEmbedder
from app.ingestion.cli import gemini_factory

REMOTE = ("192.0.2.1", 443)


def test_a_socket_connection_to_a_remote_address_is_blocked(network_guard: NetworkGuard) -> None:
    sock = socket.socket()
    sock.settimeout(0.5)
    with sock, pytest.raises(NetworkBlocked):
        sock.connect(REMOTE)
    assert network_guard.attempts == ["connect to ('192.0.2.1', 443)"]
    network_guard.attempts.clear()  # expected in THIS test; anywhere else it fails the test


def test_a_dns_lookup_of_a_remote_name_is_blocked(network_guard: NetworkGuard) -> None:
    with pytest.raises(NetworkBlocked):
        socket.getaddrinfo("ntsb-guard-check.invalid", 443)
    assert network_guard.attempts == ["DNS lookup of 'ntsb-guard-check.invalid'"]
    network_guard.attempts.clear()


def test_gemini_embedder_without_a_mock_transport_cannot_send(
    network_guard: NetworkGuard, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(gemini, "BASE_URL", "https://192.0.2.1/v1beta")  # never Google
    embedder = GeminiEmbedder(
        "fake-key",
        budget=DailyBudget(None),
        client=httpx.Client(timeout=0.5),
        max_attempts=1,
        sleep=lambda s: None,
    )
    with pytest.raises(NetworkBlocked):
        embedder.embed_raw(["text"], "RETRIEVAL_DOCUMENT")
    assert network_guard.attempts
    network_guard.attempts.clear()


def test_localhost_is_allowed() -> None:
    with socket.socket() as server:
        server.bind(("127.0.0.1", 0))
        server.listen()
        with socket.create_connection(server.getsockname(), timeout=1):
            pass


def test_a_swallowed_network_error_still_fails_the_test(pytester: pytest.Pytester) -> None:
    pytester.makeconftest("from netguard import network_guard, no_real_key  # noqa: F401")
    pytester.makepyfile(
        test_inner="""
        import socket

        def test_code_that_hides_the_error():
            try:
                socket.create_connection(("192.0.2.1", 443), timeout=0.5)
            except BaseException:
                pass  # e.g. a retry loop that catches everything

        def test_offline_code():
            assert 1 + 1 == 2
        """
    )
    result = pytester.runpytest("-p", "no:cacheprovider")
    result.stdout.fnmatch_lines(["*Test tried to use the network*192.0.2.1*"])
    result.assert_outcomes(passed=2, errors=1)  # the hiding test errors at teardown


def test_tests_cannot_see_the_real_key_or_the_real_ledger() -> None:
    settings = get_settings()
    key = settings.gemini_api_key
    hidden = key is not None and key.get_secret_value() == ""
    assert hidden, "the real key is visible to tests"  # never compare the value: it would print
    assert settings.embedding_ledger_path != DEFAULT_LEDGER_PATH
    with pytest.raises(EmbeddingError, match="GEMINI_API_KEY is not set"):
        gemini_factory(1, DailyBudget(None))  # the ingest command's real embedder


def test_without_the_guard_a_key_in_dotenv_would_be_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env_file = tmp_path / ".env"
    env_file.write_text("GEMINI_API_KEY=key-from-a-dotenv-file\n")
    hidden = Settings(_env_file=env_file).gemini_api_key  # type: ignore[call-arg]
    assert hidden is not None and hidden.get_secret_value() == ""  # the guard's "" wins
    monkeypatch.delenv("GEMINI_API_KEY")
    visible = Settings(_env_file=env_file).gemini_api_key  # type: ignore[call-arg]
    assert visible is not None and visible.get_secret_value() == "key-from-a-dotenv-file"


def test_groq_judge_without_a_mock_transport_cannot_send(
    network_guard: NetworkGuard, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.evaluation import groq
    from app.evaluation.groq import GroqJudgeModel, TokenLedger

    monkeypatch.setattr(groq, "BASE_URL", "https://192.0.2.1/openai/v1")  # never Groq
    judge = GroqJudgeModel(
        "fake-key",
        model="openai/gpt-oss-120b",
        ledger=TokenLedger(None),
        max_requests_per_run=1,
        client=httpx.Client(timeout=0.5),
        max_attempts=1,
        sleep=lambda s: None,
    )
    with pytest.raises(NetworkBlocked):
        judge.generate("system", "prompt", {"type": "object"})
    assert network_guard.attempts
    network_guard.attempts.clear()


def test_the_real_groq_key_and_judge_ledger_are_hidden_from_tests() -> None:
    settings = get_settings()
    assert settings.groq_api_key is None or not settings.groq_api_key.get_secret_value()
    assert "judge_usage.sqlite" in str(settings.judge_ledger_path)
    assert settings.judge_ledger_path.parent != DEFAULT_LEDGER_PATH.parent
