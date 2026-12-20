"""Backward-compatible bridge: a single function ADARSH's existing dispatchers can call. Never raises into the host app."""
from __future__ import annotations

import asyncio

from .config import ResearchConfig, enabled

_ENGINE = None


def _engine():
    global _ENGINE
    if _ENGINE is None:
        from .engine import ResearchEngine
        _ENGINE = ResearchEngine(ResearchConfig.from_env())
    return _ENGINE


async def handle_async(request: dict) -> dict | None:
    """Handle {"deep_research": {"question": str, "depth": str}}. Returns None when the engine is off or the key is absent,
    so callers fall through to their existing behaviour unchanged. Never raises into the host application."""
    if not enabled() or not isinstance(request, dict) or "deep_research" not in request:
        return None
    spec = request.get("deep_research")
    q = spec.get("question") if isinstance(spec, dict) else spec
    depth = spec.get("depth", "quick") if isinstance(spec, dict) else "quick"
    if not isinstance(q, str) or len(q.strip()) < 3:
        return {"error": "deep_research needs a 'question' of at least 3 characters"}
    try:
        rep = await _engine().run(q, depth)
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        return {"error": f"research failed: {type(exc).__name__}"}
    return {"deep_research": {"session_id": rep.session_id, "markdown": rep.markdown,
                              "claims": [{"text": c.text, "state": c.state.value, "independent_sources": c.independent_sources}
                                         for c in rep.claims], "gaps": [str(g) for g in rep.gaps]}}


def handle(request: dict) -> dict | None:
    """Synchronous wrapper (own event loop). Use handle_async from async code."""
    if not enabled() or not isinstance(request, dict) or "deep_research" not in request:
        return None
    return asyncio.run(handle_async(request))


def as_chat_reply(out: dict) -> dict:
    """Shape an integration result as ADARSH's usual {"type": "text"} chat reply (plus the structured payload)."""
    if "error" in out:
        return {"type": "text", "text": out["error"]}
    dr = out["deep_research"]
    return {"type": "text", "text": dr["markdown"], "deep_research": dr}
