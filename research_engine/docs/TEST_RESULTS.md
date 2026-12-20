# Test results (what was actually executed)

Environment: sandbox, Python 3.13 (pytest only exists there), no network, no package installs. Optional packages **not** present: httpx, fastapi, yt-dlp, youtube-transcript-api, trafilatura, playwright browsers.
Present: starlette 1.7.0, openssl (used to create a throwaway certificate for the real-TLS test).

## Research Engine suite — EXECUTED
`python -m pytest research_engine/tests -q` -> **130 passed, 1 skipped** (about 4 s).
The skipped file is `test_re_integration_live.py` (needs httpx + fastapi + the ADARSH checkout). It was **not run**.
Also executed: `compileall` + import of all modules under Python 3.11 and 3.12 (OK); `python -m research_engine selfcheck` (PASS); patch dry-run, real apply on a scratch copy, and `py_compile` of the patched files (OK).

Covered: IP/URL policy tables, DNS-rebinding pinning, per-hop redirect validation, size/decompression-bomb limits, malformed responses, chunked/gzip/deflate,
timeouts, retry rules, real TLS hostname verification, providers (parsing fixtures), robots policy, page-reader outcomes (403/paywall/captcha/pdf),
extraction, numeric comparison, verifier rules (copies, same publisher, wire stories, conflicts, hedging, staleness, quote validation, YouTube cap),
YouTube parsing/VTT/fallbacks, memory (persistence, v1->v2 migration, cascade, related sessions), engine (rounds, cancellation, failures, XSS-safe report),
stand-alone OpenAI-compatible service over real loopback sockets (models list matches ADARSH's id regex, chat shape, ADARSH history-block stripping, streaming, auth, limits, timeout, concurrency), API via raw ASGI (auth fail-closed, route order, SSE, cancel, limits), import hygiene, source-pattern scan.

## Existing ADARSH suite — NOT executed successfully
`python -m pytest tests` on an untouched copy fails at collection: `ModuleNotFoundError: No module named 'httpx'` (37 modules; 446 tests could not run).
Nothing can be concluded about their pass/fail state. Run in your environment:
`pip install -r requirements-android.txt pytest fastapi==0.162.0 && python -m pytest tests -q` (before and after installing the engine; results should be identical).

## Not tested against real services
DuckDuckGo, Wikipedia, arXiv, OpenAlex, Crossref, Semantic Scholar, SearXNG, YouTube, yt-dlp, youtube-transcript-api, Playwright, trafilatura, live TLS sites.
Next reproducible command: `python -m research_engine ask "your question" --depth quick` on a machine with internet; failures appear under "Provider problems" in the report.

## Integrity
`diff -rq` original vs backup: identical. No file of the original project was modified by this work.

## Checked against the original source (read-only, on a scratch copy)
`config.validate_open_models_server_url` accepts `http://127.0.0.1:8765/v1`, `http://localhost:8765/v1`, `https://research.example.com/v1`; rejects `http://192.168.1.5:8765/v1`.
