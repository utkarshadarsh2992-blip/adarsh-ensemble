# Project audit (Phase 1)

Scope: the supplied `adarsh-ensemble-main` zip and the pasted installer draft. The original tree was backed up and verified byte-identical
(`diff -rq`) before any work; it was never edited.

## What ADARSH is (measured, not assumed)
- ~131 Python files, 446 collected tests, a Kotlin/Android shell (Chaquopy, Python 3.12, only `httpx` + `python-dotenv` installed), a JS/TS UI, Supabase.
- FastAPI `main.py`: fail-closed auth (`_authorized`), body-size middleware, in-flight semaphore, startup check for `APP_API_KEY`/`ALLOW_ANONYMOUS`.
- Optional features are separate modules routed by a top-level request key in `chat_adapter.handle` and `android_entry.handle`
  (`source_review`, `open_models`, `tts`, `lesson`, `site`). That is the pattern the engine follows (`deep_research`).
- Existing research layer: `research.py`, `sources.py`, `standard_sources.py`, `pipeline.py`. The existing `RESEARCH` flag belongs to it, so the engine uses its own `RESEARCH_ENGINE` flag.
- `source_review.py` is a reviewer of the app's own source code, not a credibility scorer.

## Findings that shaped the design
1. The pasted integration guide targeted interfaces that do not exist (`AGENT_ROLES`, a provider registry, a credibility heuristic in `source_review.py`). It was discarded.
2. `sources._SafeClient` validates DNS and then lets httpx resolve again (DNS-rebinding window) and calls blocking `getaddrinfo` inside async code. It cannot satisfy the rebinding requirement, so the engine has its own client and the existing one is unchanged.
3. Android packages only `*.py`, `voice_v6/**`, `actions/**` and excludes `main.py`. A new package is **not** in the APK unless the Gradle include (patch 03) is applied.
4. The Android build fails if the source-review index exceeds 512 files / 4 MiB (`scripts/build_offline_reference.py`).
   Measured with the repo's own builder: original 307 files / 3,768,788 bytes; with the engine added 339 files / 3,985,189 bytes (limit 4,194,304). It fits, with ~209 KB headroom.
5. CI runs `pytest tests` only; `research_engine/tests` runs in CI only if patch 04 is applied.
6. The existing suite could not be executed in the build environment (no `httpx`, installs disabled): 37 modules error at import. See TEST_RESULTS.md. This is an environment limit, not evidence about ADARSH.
