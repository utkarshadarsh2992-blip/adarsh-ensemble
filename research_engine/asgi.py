"""Optional server wrapper that adds the Research Engine to the EXISTING ADARSH app without editing main.py.

Run instead of `main:app`:   uvicorn research_engine.asgi:app
ADARSH's `main.app` is imported unchanged and its own routes/middleware keep working exactly as before. The engine is mounted at
/api/research and is inert unless RESEARCH_ENGINE=1. Auth reuses ADARSH's own `main._authorized` when it exists.
"""
from __future__ import annotations

from .config import ResearchConfig
from .log import get_logger

log = get_logger("asgi")


def _adarsh_auth():
    try:
        import main as adarsh_main                                          # the existing backend, untouched
    except Exception:
        return None, None
    check = getattr(adarsh_main, "_authorized", None)
    if not callable(check):
        return adarsh_main, None

    def auth(request) -> bool:
        try:
            return bool(check(request.headers.get("x-api-key"), request.headers.get("authorization")))
        except Exception:
            return False
    return adarsh_main, auth


def create_app():
    adarsh_main, auth = _adarsh_auth()
    if adarsh_main is None:
        raise RuntimeError("cannot import ADARSH's main.py; run from the project root")
    app = adarsh_main.app
    try:
        from .api import build_app
        app.mount("/api/research", build_app(auth=auth))                  # fail-closed if no auth is available
    except ImportError as exc:
        log.warning("research api not mounted (missing dependency): %s", exc)
    return app


app = create_app()
