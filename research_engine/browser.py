"""Page reading: safe HTTP first, optional Playwright for JavaScript pages. CAPTCHAs, logins and paywalls are reported, never bypassed."""
from __future__ import annotations

import asyncio
import re

from .extractor import extract_with_optional_trafilatura
from .http_client import HttpError
from .log import get_logger
from .schemas import SearchHit, SourceRecord, SourceType
from .security import UrlBlocked
from .textutil import canonical_url, normalize_space, sha256_text

log = get_logger("browser")
_TYPE = {"wikipedia": SourceType.WIKIPEDIA, "arxiv": SourceType.ARXIV, "openalex": SourceType.OPENALEX,
         "crossref": SourceType.CROSSREF, "semantic_scholar": SourceType.SEMANTIC_SCHOLAR}
_CHALLENGE = re.compile(r"(captcha|verify (?:that )?you are (?:a )?human|are you a robot|unusual traffic|enable javascript to|"
                        r"access denied|cf-chl|just a moment\.\.\.)", re.I)
_PAYWALL = re.compile(r"(subscribe to (?:continue|read)|sign in to (?:continue|read)|create a free account to read|"
                      r"this content is for subscribers)", re.I)
TEXT_TYPES = ("text/html", "application/xhtml+xml", "text/plain")


def source_from_hit(hit: SearchHit, max_chars: int) -> SourceRecord | None:
    """Scholarly APIs return real abstracts; use that text directly (it was fetched, so quotes from it are verifiable)."""
    if not hit.abstract or len(hit.abstract) < 60:
        return None
    text = normalize_space(hit.abstract)[:max_chars]
    return SourceRecord(url=hit.url, canonical_url=canonical_url(hit.url), title=hit.title, authors=list(hit.authors),
                        published_date=hit.published_date, source_type=_TYPE.get(hit.provider, SourceType.WEB),
                        content_hash=sha256_text(text), text=text, metadata={"provider": hit.provider, "text_is": "abstract"})


class PlaywrightRenderer:
    """Opt-in. Every browser sub-request is re-issued through SafeHttpClient, so SSRF rules also bind the browser."""

    def __init__(self, cfg, client):
        self.cfg, self.client = cfg, client

    async def render(self, url: str) -> str:
        from playwright.async_api import async_playwright                    # optional dependency
        import os
        args = ["--no-sandbox"] if hasattr(os, "geteuid") and os.geteuid() == 0 else []
        async with async_playwright() as pw:
            browser = await pw.chromium.launch(headless=True, args=args)
            try:
                ctx = await browser.new_context(user_agent=self.cfg.user_agent, accept_downloads=False,
                                                service_workers="block", java_script_enabled=True)
                await ctx.add_init_script("window.WebSocket = undefined; window.EventSource = undefined;")

                async def handler(route):
                    req = route.request
                    if req.method != "GET" or req.resource_type in ("media", "font", "websocket", "eventsource"):
                        await route.abort()
                        return
                    try:
                        r = await self.client.get(req.url, use_cache=False)
                        await route.fulfill(status=r.status, body=r.body,
                                            headers={"content-type": r.headers.get("content-type", "text/plain")})
                    except (UrlBlocked, HttpError):
                        await route.abort()
                await ctx.route("**/*", handler)
                page = await ctx.new_page()
                await asyncio.wait_for(page.goto(url, wait_until="domcontentloaded"), self.cfg.request_timeout)
                await page.wait_for_timeout(1000)
                return await page.content()
            finally:
                await browser.close()


class PageReader:
    def __init__(self, cfg, client, robots=None, renderer=None):
        self.cfg, self.client, self.robots = cfg, client, robots
        self.renderer = renderer if renderer is not None else (PlaywrightRenderer(cfg, client) if cfg.enable_browser else None)

    def _fail(self, url, why, hit=None) -> SourceRecord:
        return SourceRecord(url=url, canonical_url=canonical_url(url), title=hit.title if hit else None, accessible=False,
                            error=why, source_type=_TYPE.get(hit.provider, SourceType.WEB) if hit else SourceType.WEB)

    async def read(self, hit: SearchHit) -> SourceRecord:
        url = hit.url
        try:
            if self.robots is not None and not await self.robots.allowed(url):
                return self._fail(url, "disallowed by robots.txt", hit)
            r = await self.client.get(url, headers={"Accept": "text/html,application/xhtml+xml,text/plain;q=0.8"})
        except UrlBlocked as exc:
            return self._fail(url, f"blocked by safety policy: {exc}", hit)
        except HttpError as exc:
            return self._fail(url, f"{type(exc).__name__}: {str(exc)[:100]}", hit)
        if r.status in (401, 402, 403) or r.status == 451:
            return self._fail(url, f"HTTP {r.status} (access restricted; not bypassed)", hit)
        if r.status != 200:
            return self._fail(url, f"HTTP {r.status}", hit)
        if r.content_type not in TEXT_TYPES:
            return self._fail(url, f"unsupported content type {r.content_type or 'unknown'}", hit)
        html_text, via = r.text, "http"
        info = extract_with_optional_trafilatura(html_text, r.final_url, self.cfg.max_text_per_source)
        if len(info["text"]) < 300 and self.renderer is not None and not _CHALLENGE.search(html_text[:6000]):
            try:
                rendered = await self.renderer.render(r.final_url)
                info2 = extract_with_optional_trafilatura(rendered, r.final_url, self.cfg.max_text_per_source)
                if len(info2["text"]) > len(info["text"]):
                    info, via = info2, "browser"
            except Exception as exc:
                log.info("browser fallback failed: %s", type(exc).__name__)
        text = info["text"]
        if len(text) < 200 and (_CHALLENGE.search(html_text[:8000]) or _CHALLENGE.search(text)):
            return self._fail(url, "bot challenge / JavaScript wall shown (not bypassed)", hit)
        if len(text) < 400 and _PAYWALL.search(html_text[:20000]):
            return self._fail(url, "paywall or login required (not bypassed)", hit)
        if len(text) < 80:
            return self._fail(url, "no readable text extracted", hit)
        canon = info["canonical_url"]
        return SourceRecord(url=r.final_url, canonical_url=canonical_url(r.final_url), title=info["title"] or hit.title,
                            authors=info["authors"] or list(hit.authors), publisher=info["publisher"],
                            published_date=info["published_date"] or hit.published_date,
                            source_type=_TYPE.get(hit.provider, SourceType.WEB), content_hash=sha256_text(text), text=text,
                            metadata={"fetched_via": via, "declared_canonical": canon})
