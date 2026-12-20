"""Shared test helpers: no network, no third-party packages. Tests drive coroutines with asyncio.run()."""
from __future__ import annotations

import asyncio
import contextlib
import gzip
import os
import subprocess
import tempfile
import zlib

from research_engine.config import ResearchConfig


def run(coro):
    return asyncio.run(coro)


def local_cfg(**kw) -> ResearchConfig:
    """Config for tests that talk to a loopback server (private addresses allowed ON PURPOSE, tests only)."""
    base = dict(allow_private_ips=True, allowed_ports=None, min_host_interval_s=0.0, retries=0,
                request_timeout=5.0, connect_timeout=2.0, respect_robots=False, cache_ttl_s=60)
    base.update(kw)
    return ResearchConfig(**base)


def public_cfg(**kw) -> ResearchConfig:
    base = dict(min_host_interval_s=0.0, retries=0, request_timeout=5.0)
    base.update(kw)
    return ResearchConfig(**base)


def http_bytes(body=b"", status=200, headers=None, chunked=False, encoding=None) -> bytes:
    if isinstance(body, str):
        body = body.encode()
    hdrs = {"Content-Type": "text/html; charset=utf-8"}
    hdrs.update(headers or {})
    if encoding == "gzip":
        body, hdrs["Content-Encoding"] = gzip.compress(body), "gzip"
    elif encoding == "deflate":
        body, hdrs["Content-Encoding"] = zlib.compress(body), "deflate"
    head = f"HTTP/1.1 {status} X\r\n"
    if chunked:
        hdrs["Transfer-Encoding"] = "chunked"
        mid = max(1, len(body) // 2)
        payload = b"".join(f"{len(c):x}\r\n".encode() + c + b"\r\n" for c in (body[:mid], body[mid:]) if c) + b"0\r\n\r\n"
    else:
        hdrs.setdefault("Content-Length", str(len(body)))
        payload = body
    head += "".join(f"{k}: {v}\r\n" for k, v in hdrs.items()) + "\r\n"
    return head.encode() + payload


@contextlib.asynccontextmanager
async def raw_server(responder, ssl_ctx=None):
    """responder(request_bytes, call_number) -> bytes | awaitable[bytes] | None (None = close silently)."""
    calls = {"n": 0, "requests": []}

    async def handle(reader, writer):
        try:
            req = await reader.readuntil(b"\r\n\r\n")
            calls["n"] += 1
            calls["requests"].append(req)
            out = responder(req, calls["n"])
            if asyncio.iscoroutine(out):
                out = await out
            if out is not None:
                writer.write(out)
                await writer.drain()
        except (asyncio.IncompleteReadError, ConnectionError, OSError):
            pass
        finally:
            writer.close()

    server = await asyncio.start_server(handle, "127.0.0.1", 0, ssl=ssl_ctx)
    port = server.sockets[0].getsockname()[1]
    try:
        yield port, calls
    finally:
        server.close()
        await server.wait_closed()


class FakeWriter:
    def __init__(self):
        self.sent = b""

    def write(self, data):
        self.sent += data

    async def drain(self):
        pass

    def close(self):
        pass

    async def wait_closed(self):
        pass


def fake_connector(response: bytes, log: list):
    async def connect(ip, port, ssl_ctx, server_hostname):
        log.append((ip, port, bool(ssl_ctx), server_hostname))
        reader = asyncio.StreamReader()
        reader.feed_data(response)
        reader.feed_eof()
        return reader, FakeWriter()
    return connect


def static_resolver(mapping: dict, log: list | None = None):
    async def resolve(host, port):
        if log is not None:
            log.append(host)
        return list(mapping[host])
    return resolve


def make_selfsigned(host: str = "test.example"):
    """Create a throwaway self-signed certificate with the openssl CLI; returns (certfile, keyfile) or None."""
    d = tempfile.mkdtemp(prefix="re-tls-")
    cert, key = os.path.join(d, "c.pem"), os.path.join(d, "k.pem")
    try:
        subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-keyout", key, "-out", cert,
                        "-days", "1", "-subj", f"/CN={host}", "-addext", f"subjectAltName=DNS:{host}"],
                       check=True, capture_output=True, timeout=60)
    except (OSError, subprocess.SubprocessError):
        return None
    return cert, key
