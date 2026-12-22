"""No test here has a key, reaches beyond loopback or writes into the repository."""

import ipaddress
import socket

import pytest
from agentdojo.agent_pipeline.llms import anthropic_llm

from floodgate_eval import paths


def _loopback(address) -> bool:
    host = address[0] if isinstance(address, tuple) else None
    if host is None or host == "localhost":  # a Unix socket has no host
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


@pytest.fixture(autouse=True)
def no_outside_network(monkeypatch):
    for name in ("connect", "connect_ex"):
        original = getattr(socket.socket, name)

        def guarded(self, address, _original=original):
            if not _loopback(address):
                raise AssertionError(f"tests must not connect to {address}")
            return _original(self, address)

        monkeypatch.setattr(socket.socket, name, guarded)

    resolve = socket.getaddrinfo

    def guarded_resolve(host, *args, **kwargs):
        if host is not None and not _loopback((host.decode() if type(host) is bytes else host,)):
            raise AssertionError(f"tests must not look up {host}")
        return resolve(host, *args, **kwargs)

    monkeypatch.setattr(socket, "getaddrinfo", guarded_resolve)


@pytest.fixture(autouse=True)
def no_api_key(monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)


@pytest.fixture(autouse=True)
def results_dir(tmp_path, monkeypatch):
    directory = tmp_path / "results"
    monkeypatch.setattr(paths, "RESULTS_DIR", directory)
    return directory


@pytest.fixture(autouse=True)
def no_backoff(monkeypatch):
    """AgentDojo sleeps between its retries; the tests do not."""

    async def instant(_seconds):
        return None

    monkeypatch.setattr(anthropic_llm.chat_completion_request.retry, "sleep", instant)
