# Architecture

```
research_engine/
  config.py     settings + budgets, flag RESEARCH_ENGINE (default OFF), read at call time
  security.py   URL/IP policy (SSRF), untrusted-text fence
  http_client.py  pinned-IP HTTP/1.1 client over asyncio streams (no proxies/cookies/keep-alive)
  robots.py     robots.txt policy        search.py  DuckDuckGo, Wikipedia, arXiv, OpenAlex, Crossref, Semantic Scholar, SearXNG
  browser.py    HTTP-first page reader, optional Playwright   extractor.py  HTML->text/metadata, claim candidates
  youtube.py    search + transcripts (no YouTube API)         verifier.py   lineage, quality, states, gaps
  quantities.py numeric/unit parsing and comparison           planner.py    heuristic plan + replan from gaps
  memory.py     SQLite (re_* tables, migrations)              report.py     cited Markdown
  engine.py     rounds loop                                   api.py        job manager + Starlette routes (SSE)
  asgi.py       optional wrapper over ADARSH main:app         integrations.py  deep_research bridge (lazy, never raises)
  service.py    stand-alone OpenAI-compatible server (/v1/models, /v1/chat/completions); zero-touch link to ADARSH's Open Models URL
  log.py        redacting logger (named log.py to avoid shadowing stdlib logging)
  __main__.py   CLI (ask / selfcheck / sessions)
```
Deviations from the requested layout: `logging.py` is `log.py`; pydantic/FastAPI are not used in the core (the Android runtime has only httpx + dotenv),
dataclasses and a Starlette router are used instead; `robots.py`, `quantities.py`, `textutil.py` were added.

## Pipeline
plan -> search (providers in parallel, failures recorded) -> read (abstract used directly for scholarly records; pages via safe HTTP, Playwright only if enabled and the page is thin)
-> extract claim sentences (verbatim) -> verify -> if gaps remain and budget allows: replan queries from structured gaps -> report -> SQLite.
Depth budgets: quick 3 queries/1 round/60 s; standard 6/2/180 s; deep 8/3/420 s; academic 8/3/480 s.

## Verification rules
- Evidence is counted per independent lineage unit. Collapsed together: identical content hash, shingle containment >= 0.5, same registrable domain,
  same wire-service story, near-identical quotes, shared "according to X" origin.
- VERIFIED: >= 2 independent, non-hedged, non-stale units, one of quality >= 0.7, no independent contradiction.
  PARTIALLY_VERIFIED: one high-quality unit, or >= 2 lower-quality units. DISPUTED: independent support and independent contradiction.
  INCONCLUSIVE: hedged/stale-only support or contradictions that trace to the same origin. UNVERIFIED: a single low-quality source (YouTube/UGC can never verify).
- Quotes must occur verbatim in stored source text; otherwise the claim is dropped. Confidence is a heuristic ordering score, not a probability.
- Numbers are compared with units, scale, year scope and context; different years/dimensions are "incomparable", not conflicts.
- Source quality is a transparent domain/type tier table (official 0.88, scholarly 0.85, preprint/edu 0.70, news 0.62, Wikipedia 0.50, web 0.45, YouTube/UGC 0.30).
  Per-domain history (seen / supporting / disputed / unusable) is recorded in `re_reliability` and shown, but does not change scores.

## What is not done (honest list)
- No LLM is used (`enable_llm` fields are reserved); planning, extraction and verification are heuristic. Heuristics miss paraphrased conflicts and can group unrelated claims.
- Quality tiers are domain-based, not an assessment of each article.
- Real-service behaviour (DuckDuckGo HTML layout, YouTube, Playwright, live TLS sites) was not tested live; see TEST_RESULTS.md.
- Chroma/sentence-transformers vector memory is only a hook (`embed_fn`); not enabled.
- HTTP/1.1 only; no proxy support, so a network that requires an HTTP proxy will fail fast with a clear error.
- PDFs are not read.
