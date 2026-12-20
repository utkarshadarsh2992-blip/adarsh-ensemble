"""API tests drive the Starlette app through a raw ASGI harness (Starlette's TestClient needs httpx, absent here)."""
import asyncio
import json

import pytest

pytest.importorskip("starlette")

from research_engine.api import build_app
from research_engine.config import ResearchConfig
from research_engine.engine import ResearchEngine
from research_engine.memory import ResearchMemory
from research_engine.tests.test_re_engine import FakeHub, FakeReader, Q
from research_engine.tests.helpers import run


async def call(app, method, path, body=None, headers=None, query=""):
    sent = json.dumps(body).encode() if body is not None else b""
    msgs = [{"type": "http.request", "body": sent, "more_body": False}]
    out = {"status": None, "body": b"", "headers": {}}

    async def receive():
        if msgs:
            return msgs.pop(0)
        await asyncio.sleep(30)                      # a connected client: no disconnect until the response is complete
        return {"type": "http.disconnect"}

    async def send(m):
        if m["type"] == "http.response.start":
            out["status"] = m["status"]
            out["headers"] = {k.decode(): v.decode() for k, v in m["headers"]}
        elif m["type"] == "http.response.body":
            out["body"] += m.get("body", b"")
    hdrs = [(k.lower().encode(), v.encode()) for k, v in (headers or {}).items()]
    scope = {"type": "http", "http_version": "1.1", "method": method, "path": path, "raw_path": path.encode(), "query_string": query.encode(),
             "headers": hdrs, "scheme": "http", "server": ("t", 80), "client": ("c", 1), "root_path": ""}
    await app(scope, receive, send)
    return out


def mk(monkeypatch, key="k", **cfgkw):
    monkeypatch.setenv("RESEARCH_ENGINE", "1")
    cfg = ResearchConfig(enable_youtube=False, api_key=key, **cfgkw)
    eng = ResearchEngine(cfg, hub=FakeHub(), reader=FakeReader(), memory=ResearchMemory(""))
    return build_app(eng), eng


H = {"x-api-key": "k"}


def test_disabled_and_auth_fail_closed(monkeypatch):
    app, _ = mk(monkeypatch)
    monkeypatch.setenv("RESEARCH_ENGINE", "0")
    assert run(call(app, "GET", "/research/sessions", headers=H))["status"] == 404
    monkeypatch.setenv("RESEARCH_ENGINE", "1")
    assert run(call(app, "GET", "/research/sessions"))["status"] == 401
    assert run(call(app, "GET", "/research/sessions", headers={"x-api-key": "wrong"}))["status"] == 401
    assert run(call(app, "GET", "/research/sessions", headers={"authorization": "Bearer k"}))["status"] == 200
    nokey, _ = mk(monkeypatch, key="")
    assert run(call(nokey, "GET", "/research/sessions"))["status"] == 401        # no key configured => closed, not open


def test_job_lifecycle_report_citations_sse_and_route_order(monkeypatch):
    app, eng = mk(monkeypatch)

    async def go():
        r = await call(app, "POST", "/research", {"question": Q, "depth": "quick"}, H)
        assert r["status"] == 202
        jid = json.loads(r["body"])["job_id"]
        s = await call(app, "GET", f"/research/{jid}/stream", headers=H)          # streams until the job ends
        text = s["body"].decode()
        assert s["headers"]["content-type"].startswith("text/event-stream")
        assert "event: plan" in text and "event: done" in text and "event: completed" in text
        st = json.loads((await call(app, "GET", f"/research/{jid}", headers=H))["body"])
        assert st["status"] == "completed"
        rep = json.loads((await call(app, "GET", f"/research/{jid}/report", headers=H))["body"])
        assert rep["claims"] and rep["markdown"].startswith("# Research report")
        md = await call(app, "GET", f"/research/{jid}/report", headers=H, query="format=md")
        assert md["headers"]["content-type"].startswith("text/markdown")
        cit = json.loads((await call(app, "GET", f"/research/{jid}/citations", headers=H))["body"])["citations"]
        assert cit and {"claim", "quote", "source_url"} <= set(cit[0])
        sess = json.loads((await call(app, "GET", "/research/sessions", headers=H))["body"])["sessions"]
        assert any(x["id"] == jid for x in sess)                                   # not shadowed by /{job_id}
        assert (await call(app, "GET", f"/research/sessions/{jid}", headers=H))["status"] == 200
        assert (await call(app, "GET", "/research/nope", headers=H))["status"] == 404
        assert (await call(app, "POST", f"/research/{jid}/cancel", headers=H))["status"] == 409   # already finished
    run(go())


def test_validation_limits_and_cancel(monkeypatch):
    app, eng = mk(monkeypatch, max_active_jobs=1)

    class Slow(FakeHub):
        async def search(self, *a, **k):
            await asyncio.sleep(5)
            return [], []
    eng.hub = Slow()

    async def go():
        assert (await call(app, "POST", "/research", {"question": "x"}, H))["status"] == 422
        assert (await call(app, "POST", "/research", {"question": Q, "depth": "mega"}, H))["status"] == 422
        assert (await call(app, "POST", "/research", {"question": "y" * 30000}, H))["status"] == 413
        r = await call(app, "POST", "/research", {"question": Q}, H)
        jid = json.loads(r["body"])["job_id"]
        assert (await call(app, "POST", "/research", {"question": Q}, H))["status"] == 429
        await asyncio.sleep(0.1)
        assert (await call(app, "POST", f"/research/{jid}/cancel", headers=H))["status"] == 200
        await asyncio.sleep(0.2)
        assert json.loads((await call(app, "GET", f"/research/{jid}", headers=H))["body"])["status"] == "cancelled"
    run(go())
