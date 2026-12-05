"""Shared test setup for default non-networked check-postpasses and provider streaming.
Tests opt into those paths only where they supply a fake transport/model.
"""
import os
import sys
import pytest
os.environ.setdefault("CHECKS_POSTPASS", "0")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
@pytest.fixture(autouse=True)
def _plain_post_by_default(monkeypatch):
    import config  # imported here, not at collection time: test modules set env vars before importing config
    monkeypatch.setattr(config, "STREAM_PROVIDERS", frozenset())
    yield


@pytest.fixture(autouse=True)
def _sources_offline(monkeypatch):
    """Unit tests must never depend on the network: the source layer returns nothing unless a test asks for it.
    tests/test_sources_pdf.py calls sources.collect()/gather() directly, which this fixture does not patch."""
    import sources

    async def _nothing(text):
        return "", []

    async def _no_rows(text, **kw):
        return []

    monkeypatch.setattr(sources, "gather", _nothing)
    monkeypatch.setattr(sources, "collect", _no_rows)
    yield


@pytest.fixture(autouse=True)
def _block_external_connections(monkeypatch):
    """A changed default route must not turn a mock-only test into a real provider call."""
    import ipaddress
    import socket

    def guard(method):
        def checked(sock, address, *args, **kwargs):
            if sock.family in (socket.AF_INET, socket.AF_INET6):
                host = str(address[0]).split("%", 1)[0]
                try:
                    local = ipaddress.ip_address(host).is_loopback
                except ValueError:
                    local = host.casefold() == "localhost"
                if not local:
                    raise ConnectionRefusedError("External network is disabled in regression tests; use a mocked transport")
            return method(sock, address, *args, **kwargs)
        return checked

    monkeypatch.setattr(socket.socket, "connect", guard(socket.socket.connect))
    monkeypatch.setattr(socket.socket, "connect_ex", guard(socket.socket.connect_ex))
