# Integration plan

Principle: ADARSH is the core; the engine is an independent capability; the bridge is minimal and optional.

| Level | What | Touches existing files? | Status |
|---|---|---|---|
| S | **Separate OpenAI-compatible service** (`python -m research_engine.service`), connected through ADARSH's existing Open Models server URL | **No** | **Recommended; tested over sockets** |
| 0 | Drop in `research_engine/` + docs; use via CLI (`python -m research_engine ask ...`) | **No** | Ready |
| 1 | Server API: `uvicorn research_engine.asgi:app` instead of `main:app`; mounts `/api/research`, reuses ADARSH auth | **No** | Written; needs your environment to test |
| 2 | Chat hook: request key `deep_research` in `chat_adapter.py` (patch 01) | Yes, +11 lines | **NOT applied; only with your explicit approval**; dry-run applies cleanly, compiles |
| 3 | Android hook (patch 02) + Gradle include (patch 03) | Yes | **NOT applied; only with your explicit approval** |
| 4 | CI runs engine tests (patch 04) | Yes | **NOT applied; only with your explicit approval** |

Safety properties of the hooks: lazy import inside the branch; `ImportError` falls through; returns `None` (falls through) when `RESEARCH_ENGINE != 1`;
the engine never raises into ADARSH; no existing function signature, schema, route or file is changed; removing the package restores prior behaviour exactly.
Android review-index budget measured with the repo's builder: 3,985,189 / 4,194,304 bytes, 339 / 512 files (fits).
