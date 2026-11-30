"""Focused regressions for the Python/runtime audit; isolated from shared test modules."""
import asyncio
import importlib
import time
import zlib

import pytest

from actions.plan import plan
from pdf_read import _streams
from voice_v6 import voice_router
from voice_v6.protocol import handle as voice_handle
from voice_v6.speech_queue import QUEUE

NOW = int(time.time() * 1000)


@pytest.mark.parametrize("text", (
    "torch kya hai",
    "I bought a torch for camping",
    "my torch is on",
    "is torch on?",
    "flashlight kya hoti hai?",
))
def test_audit_v2_torch_mentions_are_not_device_commands(text):
    assert plan(text, "standard", NOW) is None


@pytest.mark.parametrize(("text", "expected"), (
    ("torch on", True),
    ("torch off", False),
    ("torch on karo", True),
    ("turn off the flashlight", False),
))
def test_audit_v2_explicit_torch_commands_still_work(text, expected):
    result = plan(text, "standard", NOW)
    assert result["steps"][0]["action"] == "torch.set"
    assert result["steps"][0]["args"]["on"] is expected


def test_audit_v2_v6_stop_during_remote_synthesis_discards_late_audio(monkeypatch):
    monkeypatch.delenv("TTS_DIR", raising=False)

    async def run_case():
        QUEUE.items.clear()
        QUEUE.active = None
        voice_router.reset()
        rid = "audit-v2-stop-race"
        await voice_router.speak({"text": "One sentence.", "response_id": rid})
        started, release = asyncio.Event(), asyncio.Event()

        async def slow_remote(_text, _voice):
            started.set()
            await release.wait()
            return b"RIFFfake-audio", "test-provider"

        pending = asyncio.create_task(voice_router.chunk({"response_id": rid, "index": 0}, slow_remote))
        try:
            await started.wait()
            stopped = voice_router.control({"response_id": rid, "action": "stop"})
            release.set()
            result = await pending
            return stopped, result
        finally:
            release.set()
            if not pending.done():
                await pending
            QUEUE.items.clear()
            QUEUE.active = None

    stopped, result = asyncio.run(run_case())
    assert stopped["ok"] is True
    assert result["type"] == "cancelled" and result["state"] == "stopped"


def test_audit_v2_v6_plan_rejects_oversized_text_before_queueing():
    too_long = "x" * (voice_router.MAX_PLAN_CHARS + 1)
    result = asyncio.run(voice_handle({"v6": "plan", "text": too_long, "response_id": "audit-v2-long"}))
    assert result["type"] == "error"
    assert QUEUE.state("audit-v2-long") == "unknown"


def _request(scope_path, bodies):
    from starlette.requests import Request

    messages = [
        {"type": "http.request", "body": body, "more_body": index < len(bodies) - 1}
        for index, body in enumerate(bodies)
    ]

    async def receive():
        return messages.pop(0)

    scope = {
        "type": "http", "asgi": {"version": "3.0", "spec_version": "2.3"},
        "http_version": "1.1", "method": "POST", "scheme": "http", "path": scope_path,
        "raw_path": scope_path.encode(), "query_string": b"", "headers": [(b"transfer-encoding", b"chunked")],
        "client": ("test", 1), "server": ("test", 80),
    }
    return Request(scope, receive)


@pytest.mark.parametrize("path", ("/ask", "/api/chat"))
def test_audit_v2_chunked_request_body_limit(path, monkeypatch):
    import main
    from starlette.responses import Response

    monkeypatch.setattr(main, "MAX_CHAT_BODY_BYTES", 4)
    called = []

    async def downstream(_request):
        called.append(True)
        return Response("reached")

    result = asyncio.run(main._reject_oversized_requests(_request(path, [b"123", b"45"]), downstream))
    assert result.status_code == 413
    assert not called


def test_audit_v2_body_limit_replays_bounded_chunked_request(monkeypatch):
    import main
    from starlette.responses import Response

    # Keep this test self-contained while proving FastAPI can still read an accepted body.
    monkeypatch.setattr(main, "MAX_CHAT_BODY_BYTES", 4)
    observed = []

    async def downstream(request):
        observed.append(await request.body())
        return Response("reached")

    result = asyncio.run(main._reject_oversized_requests(_request("/ask", [b"12", b"34"]), downstream))
    assert result.status_code == 200 and observed == [b"1234"]


def test_audit_v2_chunked_body_limit_through_fastapi_asgi(monkeypatch):
    import httpx
    import main

    monkeypatch.setenv("APP_API_KEY", "audit-only-secret")
    monkeypatch.setenv("ALLOW_ANONYMOUS", "0")
    monkeypatch.setattr(main, "MAX_CHAT_BODY_BYTES", 4)

    async def payload():
        yield b'{"q'
        yield b'"question":"too big"}'

    async def call():
        transport = httpx.ASGITransport(app=main.app)
        async with httpx.AsyncClient(transport=transport, base_url="http://audit.test") as client:
            return await client.post("/ask", content=payload(), headers={"X-API-Key": "audit-only-secret"})

    response = asyncio.run(call())
    assert response.status_code == 413
    assert response.json() == {"error": "Request body is too large"}


def _deflated_stream(data):
    return b"<< /Filter /FlateDecode >>\nstream\n" + zlib.compress(data) + b"\nendstream\n"


def test_audit_v2_pdf_fallback_has_aggregate_inflation_budget(monkeypatch):
    import pdf_read

    monkeypatch.setattr(pdf_read, "MAX_STREAM_BYTES", 100)
    monkeypatch.setattr(pdf_read, "MAX_TOTAL_STREAM_BYTES", 150)
    monkeypatch.setattr(pdf_read, "MAX_STREAMS", 10)
    streams = _streams(_deflated_stream(b"A" * 100) + _deflated_stream(b"B" * 100))
    assert len(streams) == 1
    assert sum(map(len, streams)) <= 150
