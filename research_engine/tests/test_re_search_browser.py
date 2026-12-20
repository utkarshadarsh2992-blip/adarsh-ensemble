"""Providers, robots, page reading, extraction and numeric parsing, using fake HTTP clients (no network)."""
import json

import pytest

from research_engine.browser import PageReader, source_from_hit
from research_engine.config import ResearchConfig
from research_engine.extractor import extract_html
from research_engine.http_client import HttpResponse, ResponseTooLarge
from research_engine.quantities import compare, parse_quantities
from research_engine.robots import RobotsChecker
from research_engine.schemas import SearchHit
from research_engine.search import (Arxiv, Crossref, DuckDuckGo, OpenAlex, ProviderError, SearchHub, SemanticScholar,
                                    Wikipedia, rank_hits, safe_xml, unwrap_ddg)
from research_engine.security import UrlBlocked
from research_engine.tests.helpers import run


class FakeClient:
    def __init__(self, routes):
        self.routes, self.calls, self.min_interval = routes, [], {}

    async def get(self, url, params=None, headers=None, **kw):
        self.calls.append(url)
        for prefix, resp in self.routes.items():
            if url.startswith(prefix):
                if isinstance(resp, Exception):
                    raise resp
                status, ctype, body = resp
                return HttpResponse(url, url, status, {"content-type": ctype}, body if isinstance(body, bytes) else body.encode())
        return HttpResponse(url, url, 404, {}, b"")


CFG = ResearchConfig()


def test_ddg_unwrap_and_parse():
    assert unwrap_ddg("//duckduckgo.com/l/?uddg=https%3A%2F%2Fexample.com%2Fa%3Fb%3D1&rut=x") == "https://example.com/a?b=1"
    page = ('<a class="result__a" href="//duckduckgo.com/l/?uddg=https%3A%2F%2Fexample.com%2Fa">Ex &amp; <b>ample</b></a>'
            '<a class="result__snippet" href="x">A snippet here</a>'
            '<a class="result__a" href="javascript:alert(1)">bad</a>')
    hits = run(DuckDuckGo(FakeClient({"https://html.duckduckgo.com": (200, "text/html", page)}), CFG).search("q"))
    assert [(h.title, h.url, h.snippet) for h in hits] == [("Ex & ample", "https://example.com/a", "A snippet here")]
    with pytest.raises(ProviderError):
        run(DuckDuckGo(FakeClient({"https://html.duckduckgo.com": (200, "text/html", "unusual traffic captcha")}), CFG).search("q"))


def test_scholarly_providers_parse_and_use_params_correctly():
    oa = {"results": [{"display_name": "T", "doi": "https://doi.org/10.1/x", "publication_date": "2024-01-02",
                       "abstract_inverted_index": {"Widgets": [0], "grow": [1], "fast": [2]}, "authorships": [{"author": {"display_name": "A"}}]}]}
    cr = {"message": {"items": [{"title": ["Paper"], "DOI": "10.2/y", "issued": {"date-parts": [[2023, 5]]}, "container-title": []},
                                {"title": [], "DOI": "10.3/z"}]}}
    ss = {"data": [{"title": "S", "url": "https://s2/x", "abstract": "abs " * 30, "year": 2022}]}
    c = FakeClient({"https://api.openalex.org": (200, "application/json", json.dumps(oa)),
                    "https://api.crossref.org": (200, "application/json", json.dumps(cr)),
                    "https://api.semanticscholar.org": (200, "application/json", json.dumps(ss))})
    h = run(OpenAlex(c, CFG).search("q"))[0]
    assert h.abstract == "Widgets grow fast" and h.url == "https://doi.org/10.1/x"
    h2 = run(Crossref(c, CFG).search("q"))
    assert len(h2) == 1 and h2[0].published_date == "2023-05" and h2[0].url == "https://doi.org/10.2/y"
    assert run(SemanticScholar(c, CFG).search("q"))[0].published_date == "2022"


def test_mailto_only_when_configured_and_wikipedia():
    seen = []

    class C(FakeClient):
        async def get(self, url, params=None, **kw):
            seen.append(params)
            return HttpResponse(url, url, 200, {"content-type": "application/json"}, b'{"results": []}')
    run(OpenAlex(C({}), CFG).search("q"))
    run(OpenAlex(C({}), ResearchConfig(contact_email="me@real.example")).search("q"))
    assert "mailto" not in seen[0] and seen[1]["mailto"] == "me@real.example"
    wiki = {"query": {"search": [{"title": "Widget thing", "snippet": "a <span>b</span>"}]}}
    h = run(Wikipedia(FakeClient({"https://en.wikipedia.org": (200, "application/json", json.dumps(wiki))}), CFG).search("q"))[0]
    assert h.url == "https://en.wikipedia.org/wiki/Widget_thing" and h.snippet == "a b"


def test_arxiv_xml_guard_and_parse():
    ok = '<feed xmlns="http://www.w3.org/2005/Atom"><entry><id>http://arxiv.org/abs/1</id><title> T  x </title><summary>S</summary><published>2024-01-01T00:00:00Z</published><author><name>N</name></author></entry></feed>'
    h = run(Arxiv(FakeClient({"https://export.arxiv.org": (200, "application/atom+xml", ok)}), CFG).search("q"))[0]
    assert h.url == "https://arxiv.org/abs/1" and h.title == "T x" and h.published_date == "2024-01-01"
    with pytest.raises(ProviderError):
        safe_xml('<!DOCTYPE x [<!ENTITY a "aaaa">]><x>&a;</x>')


def test_rank_hits_handles_missing_text_and_dedups():
    hits = [SearchHit("Widget adoption", "https://a.example/x?utm_source=z", None), SearchHit("Other", "https://b.example/", "widget adoption rate"),
            SearchHit("Widget adoption", "https://www.a.example/x", "adoption", provider="wikipedia")]
    out = rank_hits(hits, "widget adoption rate")
    assert len(out) == 2 and out[0].url.startswith("https://a.example") or out[0].url == "https://b.example/"


def test_hub_contains_failures_and_crashes():
    class Bad:
        name = "bad"
        async def search(self, q, n): raise RuntimeError("boom")

    class Good:
        name = "duckduckgo"
        async def search(self, q, n): return [SearchHit("t", "https://x.example/", None, "duckduckgo")]
    hub = SearchHub(None, CFG, providers=[Bad(), Good()])
    hub.providers["bad"] = Bad()
    hub.choose = lambda kind: ["bad", "duckduckgo"]
    hits, fails = run(hub.search(["q"]))
    assert len(hits) == 1 and fails and fails[0]["provider"] == "bad"


def test_robots_policy():
    def rc(routes, enabled=True):
        return RobotsChecker(FakeClient(routes), "AdarshResearchEngine/1.0", enabled)
    robots = "User-agent: *\nDisallow: /private\nCrawl-delay: 2\n"
    c = rc({"https://a.example/robots.txt": (200, "text/plain", robots)})
    assert run(c.allowed("https://a.example/public")) and not run(c.allowed("https://a.example/private/x"))
    assert c.client.min_interval["a.example"] == 2.0
    assert run(rc({"https://a.example/robots.txt": (404, "text/plain", "")}).allowed("https://a.example/p"))     # no file = allowed
    assert not run(rc({"https://a.example/robots.txt": (503, "text/plain", "")}).allowed("https://a.example/p"))  # server error = no
    assert not run(rc({"https://a.example/robots.txt": ResponseTooLarge("x")}).allowed("https://a.example/p"))
    assert not run(rc({"https://a.example/robots.txt": UrlBlocked("x")}).allowed("https://a.example/p"))
    assert run(rc({}, enabled=False).allowed("https://a.example/private"))


GOOD = "<html><head><title>T</title></head><body><article>" + "".join(f"<p>Paragraph {i}: the global rate of widget adoption was 42% in 2024, according to survey wave {i}.</p>" for i in range(8)) + "</article></body></html>"


def test_page_reader_outcomes():
    hit = SearchHit("t", "https://p.example/a")
    def reader(resp, robots=None, renderer=None):
        return PageReader(ResearchConfig(), FakeClient({"https://p.example": resp}), robots, renderer)
    s = run(reader((200, "text/html; charset=utf-8", GOOD)).read(hit))
    assert s.accessible and "42%" in s.text and s.content_hash and s.metadata["fetched_via"] == "http"
    for resp, needle in [((403, "text/html", "x"), "not bypassed"), ((404, "text/html", "x"), "HTTP 404"),
                         ((200, "application/pdf", b"%PDF"), "unsupported"),
                         ((200, "text/html", "<html><body>Please verify you are human captcha</body></html>"), "bot challenge"),
                         ((200, "text/html", "<html><body><p>Subscribe to continue reading this article</p></body></html>"), "paywall")]:
        r = run(reader(resp).read(hit))
        assert not r.accessible and needle in r.error, (resp, r.error)

    class NoRobots:
        async def allowed(self, url): return False
    assert "robots" in run(reader((200, "text/html", GOOD), NoRobots()).read(hit)).error
    assert "blocked by safety" in run(PageReader(ResearchConfig(), FakeClient({"https://p.example": UrlBlocked("private ip")})).read(hit)).error


def test_browser_fallback_only_for_thin_pages_and_never_for_challenges():
    class R:
        def __init__(self): self.n = 0
        async def render(self, url):
            self.n += 1
            return GOOD
    thin = "<html><body><div id=app></div><script>render()</script></body></html>"
    r = R()
    s = run(PageReader(ResearchConfig(), FakeClient({"https://p.example": (200, "text/html", thin)}), None, r).read(SearchHit("t", "https://p.example/a")))
    assert s.accessible and s.metadata["fetched_via"] == "browser" and r.n == 1
    r2 = R()
    s2 = run(PageReader(ResearchConfig(), FakeClient({"https://p.example": (200, "text/html", "<body>captcha required</body>")}), None, r2).read(SearchHit("t", "https://p.example/a")))
    assert not s2.accessible and r2.n == 0


def test_source_from_hit_uses_abstract_only_when_substantial():
    assert source_from_hit(SearchHit("t", "https://x", abstract="short"), 1000) is None
    s = source_from_hit(SearchHit("t", "https://doi.org/1", abstract="word " * 30, provider="openalex"), 1000)
    assert s.metadata["text_is"] == "abstract" and s.source_type.value == "openalex"


def test_extract_html_edge_cases():
    assert extract_html("")["text"] == "" and "unclosed" in extract_html("<<<>>><p>unclosed")["text"]
    i = extract_html('<link rel="canonical" href="https://c.example/x"><meta name="author" content="A, B"><p>hi there you</p>')
    assert i["canonical_url"] == "https://c.example/x" and i["authors"] == ["A", "B"]


def test_quantities_extra_cases():
    q = lambda t: parse_quantities(t)[0]
    assert compare(q("5 km"), q("5000 meters")) == "agree"
    assert compare(q("$5 billion deal"), q("$5bn deal")) == "agree"
    assert compare(q("about 100 people attended"), q("120 people attended")) == "agree"
    assert compare(q("10 km"), q("30 percent")) == "incomparable"
    assert parse_quantities("COVID-19 in 2024") == []
