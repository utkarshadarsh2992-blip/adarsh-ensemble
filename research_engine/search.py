"""Free search providers. Each provider: async search(query, limit) -> list[SearchHit]. SearchHub fans out, de-duplicates, ranks."""
from __future__ import annotations

import asyncio
import html
import json
import re
import urllib.parse
import xml.etree.ElementTree as ET

from .http_client import HttpError
from .log import get_logger
from .schemas import SearchHit
from .textutil import canonical_url, content_terms, host_of, md_escape, normalize_space, parse_date, registrable_domain

log = get_logger("search")
JSON_ACCEPT = {"Accept": "application/json"}


class ProviderError(RuntimeError):
    pass


def _strip_tags(s: str) -> str:
    return normalize_space(html.unescape(re.sub(r"<[^>]+>", " ", s or "")))


def unwrap_ddg(href: str) -> str:
    """DuckDuckGo wraps results as //duckduckgo.com/l/?uddg=<encoded target>."""
    href = html.unescape(href.strip())
    if href.startswith("//"):
        href = "https:" + href
    p = urllib.parse.urlsplit(href)
    if p.hostname and p.hostname.endswith("duckduckgo.com") and p.path.startswith("/l/"):
        target = urllib.parse.parse_qs(p.query).get("uddg", [""])[0]
        return target
    return href


def safe_xml(text: str) -> ET.Element:
    """Parse XML from the network; refuse DTDs/entities outright (billion-laughs / XXE)."""
    if re.search(r"<!(DOCTYPE|ENTITY)", text, re.I):
        raise ProviderError("xml with DOCTYPE/ENTITY refused")
    try:
        return ET.fromstring(text)
    except ET.ParseError as exc:
        raise ProviderError(f"xml parse error: {exc}") from None


class Provider:
    name = "base"

    def __init__(self, client, cfg, robots=None):
        self.client, self.cfg, self.robots = client, cfg, robots

    async def search(self, query: str, limit: int = 8) -> list:
        raise NotImplementedError

    async def _json(self, url, params=None):
        try:
            r = await self.client.get(url, params=params, headers=JSON_ACCEPT)
        except HttpError as exc:
            raise ProviderError(f"{self.name}: {type(exc).__name__}: {exc}") from None
        if r.status != 200:
            raise ProviderError(f"{self.name}: HTTP {r.status}")
        try:
            return json.loads(r.text)
        except ValueError:
            raise ProviderError(f"{self.name}: invalid JSON") from None


class DuckDuckGo(Provider):
    name = "duckduckgo"
    URL = "https://html.duckduckgo.com/html/"

    async def search(self, query, limit=8):
        full = self.URL + "?" + urllib.parse.urlencode({"q": query})
        if self.robots is not None and not await self.robots.allowed(full):
            raise ProviderError("duckduckgo: disallowed by robots.txt")
        try:
            r = await self.client.get(self.URL, params={"q": query})
        except HttpError as exc:
            raise ProviderError(f"duckduckgo: {type(exc).__name__}: {exc}") from None
        if r.status != 200:
            raise ProviderError(f"duckduckgo: HTTP {r.status}")
        text = r.text
        if re.search(r"anomaly|unusual traffic|captcha", text[:5000], re.I) and "result__a" not in text:
            raise ProviderError("duckduckgo: bot challenge shown (not bypassed)")
        hits = []
        for m in re.finditer(r'<a[^>]+class="[^"]*result__a[^"]*"[^>]*href="([^"]+)"[^>]*>(.*?)</a>', text, re.S):
            url = unwrap_ddg(m.group(1))
            if not url.startswith(("http://", "https://")):
                continue
            tail = text[m.end():m.end() + 3000]
            sn = re.search(r'class="[^"]*result__snippet[^"]*"[^>]*>(.*?)</(?:a|div|td)>', tail, re.S)
            hits.append(SearchHit(_strip_tags(m.group(2)), url, _strip_tags(sn.group(1)) if sn else None, self.name))
            if len(hits) >= limit:
                break
        return hits


class SearxNG(Provider):
    name = "searxng"

    async def search(self, query, limit=8):
        base = self.cfg.searxng_url.rstrip("/")
        data = await self._json(base + "/search", {"q": query, "format": "json"})
        out = []
        for it in (data.get("results") or [])[:limit]:
            if it.get("url"):
                out.append(SearchHit(normalize_space(it.get("title") or it["url"]), it["url"],
                                     normalize_space(it.get("content") or "") or None, self.name,
                                     published_date=it.get("publishedDate")))
        return out


class Wikipedia(Provider):
    name = "wikipedia"
    API = "https://en.wikipedia.org/w/api.php"

    async def search(self, query, limit=5):
        d = await self._json(self.API, {"action": "query", "list": "search", "srsearch": query, "srlimit": limit,
                                        "format": "json", "utf8": 1})
        out = []
        for it in (d.get("query") or {}).get("search", []):
            title = it.get("title", "")
            url = "https://en.wikipedia.org/wiki/" + urllib.parse.quote(title.replace(" ", "_"))
            out.append(SearchHit(title, url, _strip_tags(it.get("snippet", "")) or None, self.name,
                                 published_date=it.get("timestamp")))
        return out


class Arxiv(Provider):
    name = "arxiv"
    API = "https://export.arxiv.org/api/query"
    NS = {"a": "http://www.w3.org/2005/Atom"}

    async def search(self, query, limit=5):
        try:
            r = await self.client.get(self.API, params={"search_query": "all:" + query, "start": 0,
                                                        "max_results": limit, "sortBy": "relevance"})
        except HttpError as exc:
            raise ProviderError(f"arxiv: {type(exc).__name__}: {exc}") from None
        if r.status != 200:
            raise ProviderError(f"arxiv: HTTP {r.status}")
        root = safe_xml(r.text)
        out = []
        for e in root.findall("a:entry", self.NS):
            url = (e.findtext("a:id", "", self.NS) or "").strip().replace("http://", "https://", 1)
            title = normalize_space(e.findtext("a:title", "", self.NS))
            summary = normalize_space(e.findtext("a:summary", "", self.NS))
            if url and title:
                out.append(SearchHit(title, url, summary[:300] or None, self.name,
                                     published_date=(e.findtext("a:published", "", self.NS) or "")[:10] or None,
                                     abstract=summary or None,
                                     authors=[normalize_space(a.findtext("a:name", "", self.NS))
                                              for a in e.findall("a:author", self.NS)][:8]))
        return out


def _abstract_from_index(inv) -> str:
    """OpenAlex stores abstracts as {word: [positions]}."""
    if not isinstance(inv, dict):
        return ""
    slots = {}
    for word, positions in inv.items():
        for p in positions if isinstance(positions, list) else []:
            if isinstance(p, int) and 0 <= p < 20000:
                slots[p] = word
    return " ".join(slots[i] for i in sorted(slots))


class OpenAlex(Provider):
    name = "openalex"
    API = "https://api.openalex.org/works"

    async def search(self, query, limit=5):
        params = {"search": query, "per-page": limit}
        if self.cfg.contact_email:
            params["mailto"] = self.cfg.contact_email
        d = await self._json(self.API, params)
        out = []
        for w in d.get("results") or []:
            doi = w.get("doi") or ""
            url = doi or ((w.get("primary_location") or {}).get("landing_page_url")) or w.get("id") or ""
            title = normalize_space(w.get("display_name") or w.get("title") or "")
            if not (url and title):
                continue
            abstract = _abstract_from_index(w.get("abstract_inverted_index"))
            out.append(SearchHit(title, url, abstract[:300] or None, self.name,
                                 published_date=w.get("publication_date"), abstract=abstract or None,
                                 authors=[(a.get("author") or {}).get("display_name", "")
                                          for a in (w.get("authorships") or [])[:8]],
                                 metadata={"cited_by": w.get("cited_by_count"), "type": w.get("type")}))
        return out


class Crossref(Provider):
    name = "crossref"
    API = "https://api.crossref.org/works"

    async def search(self, query, limit=5):
        params = {"query": query, "rows": limit}
        if self.cfg.contact_email:
            params["mailto"] = self.cfg.contact_email
        d = await self._json(self.API, params)
        out = []
        for it in (d.get("message") or {}).get("items", []):
            titles = it.get("title") or []
            title = normalize_space(titles[0]) if titles else ""
            doi = it.get("DOI")
            if not (title and doi):
                continue
            parts = ((it.get("issued") or {}).get("date-parts") or [[None]])[0]
            date = "-".join(f"{int(x):02d}" if i else str(x) for i, x in enumerate(parts) if x) or None
            cont = it.get("container-title") or []
            abstract = _strip_tags(it.get("abstract") or "")
            out.append(SearchHit(title, "https://doi.org/" + doi, abstract[:300] or None, self.name,
                                 published_date=date, abstract=abstract or None,
                                 authors=[normalize_space(f"{a.get('given', '')} {a.get('family', '')}")
                                          for a in (it.get("author") or [])[:8]],
                                 metadata={"container": cont[0] if cont else None}))
        return out


class SemanticScholar(Provider):
    name = "semantic_scholar"
    API = "https://api.semanticscholar.org/graph/v1/paper/search"

    async def search(self, query, limit=5):
        d = await self._json(self.API, {"query": query, "limit": limit,
                                        "fields": "title,abstract,year,url,authors,citationCount,externalIds"})
        out = []
        for p in d.get("data") or []:
            title = normalize_space(p.get("title") or "")
            url = p.get("url") or ""
            if title and url:
                ab = normalize_space(p.get("abstract") or "")
                out.append(SearchHit(title, url, ab[:300] or None, self.name,
                                     published_date=str(p["year"]) if p.get("year") else None, abstract=ab or None,
                                     authors=[a.get("name", "") for a in (p.get("authors") or [])[:8]],
                                     metadata={"cited_by": p.get("citationCount")}))
        return out


WEB = ("duckduckgo", "searxng")
SCHOLARLY = ("openalex", "crossref", "arxiv", "semantic_scholar")
ALL = {c.name: c for c in (DuckDuckGo, SearxNG, Wikipedia, Arxiv, OpenAlex, Crossref, SemanticScholar)}


def rank_hits(hits: list, query: str, preferences=()) -> list:
    """Order hits by query-term overlap, provider agreement and preferences. Pure; never raises on missing text."""
    q = content_terms(query)
    seen: dict = {}
    for h in hits:
        key = canonical_url(h.url)
        seen.setdefault(key, []).append(h)
    scored = []
    for key, group in seen.items():
        h = group[0]
        terms = content_terms(f"{h.title} {h.snippet or ''}")
        rel = len(terms & q) / max(1, len(q))
        score = rel + 0.15 * (len({g.provider for g in group}) - 1)
        if h.abstract:
            score += 0.05
        if any(p in registrable_domain(host_of(h.url)) or p == h.provider for p in preferences):
            score += 0.1
        scored.append((score, h))
    scored.sort(key=lambda t: -t[0])
    return [h for _, h in scored]


class SearchHub:
    def __init__(self, client, cfg, robots=None, providers=None):
        self.cfg = cfg
        if providers is None:
            names = ["duckduckgo", "wikipedia", "openalex", "crossref", "arxiv", "semantic_scholar"]
            if cfg.searxng_url:
                names.insert(0, "searxng")
            providers = [ALL[n](client, cfg, robots) for n in names]
        self.providers = {p.name: p for p in providers}

    def choose(self, plan_kind: str) -> list:
        order = {"academic": [*SCHOLARLY, "wikipedia", *WEB], "general": [*WEB, "wikipedia", "openalex"],
                 "news": [*WEB, "wikipedia"]}.get(plan_kind, [*WEB, "wikipedia", "openalex"])
        return [n for n in order if n in self.providers]

    async def search(self, queries: list, kind: str = "general", per_provider: int = 6, preferences=()):
        names = self.choose(kind)
        failures: list = []

        async def one(name, q):
            try:
                return await asyncio.wait_for(self.providers[name].search(q, per_provider), self.cfg.request_timeout + 5)
            except (ProviderError, asyncio.TimeoutError, HttpError, ValueError) as exc:
                failures.append({"provider": name, "query": q, "error": md_escape(str(exc) or type(exc).__name__, 200)})
                return []
            except Exception as exc:                                     # a broken provider must never sink the run
                log.warning("provider %s crashed: %s", name, type(exc).__name__)
                failures.append({"provider": name, "query": q, "error": f"unexpected {type(exc).__name__}"})
                return []
        results = await asyncio.gather(*(one(n, q) for q in queries for n in names))
        hits = [h for r in results for h in r]
        return rank_hits(hits, " ".join(queries), preferences), failures
