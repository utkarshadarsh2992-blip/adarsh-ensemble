"""Tests that need the REAL ADARSH app (httpx, fastapi, the project's own modules).

They are skipped where those packages are absent. They were NOT executed in the environment this package was built in (no httpx /
fastapi there); run them in your project environment:  python -m pytest research_engine/tests/test_re_integration_live.py -v
"""
import asyncio
import importlib
import os
import sys

import pytest

httpx = pytest.importorskip("httpx")
pytest.importorskip("fastapi")

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)
if not os.path.exists(os.path.join(ROOT, "chat_adapter.py")):
    pytest.skip("not inside an ADARSH checkout", allow_module_level=True)


def _hook_applied(name):
    return "research_engine" in open(os.path.join(ROOT, name), encoding="utf-8").read()


def test_asgi_wrapper_keeps_existing_routes_and_adds_research(monkeypatch):
    monkeypatch.setenv("ALLOW_ANONYMOUS", "1")
    before = importlib.import_module("main")
    routes_before = {getattr(r, "path", None) for r in before.app.routes}
    asgi = importlib.import_module("research_engine.asgi")
    paths = {getattr(r, "path", None) for r in asgi.app.routes}
    assert routes_before <= paths                                   # nothing existing was removed or replaced
    assert any(p == "/api/research" for p in paths)


@pytest.mark.skipif(not os.path.exists(os.path.join(ROOT, "chat_adapter.py")), reason="no checkout")
def test_chat_adapter_unchanged_when_engine_disabled(monkeypatch):
    if not _hook_applied("chat_adapter.py"):
        pytest.skip("optional hook patch 01 not applied")
    monkeypatch.delenv("RESEARCH_ENGINE", raising=False)
    import chat_adapter
    out = asyncio.run(chat_adapter.handle({"ping": True}))
    assert out == {"ok": True}
    out = asyncio.run(chat_adapter.handle({"deep_research": {"question": "anything"}}))
    assert not (isinstance(out, dict) and "deep_research" in out)    # disabled => no research output
