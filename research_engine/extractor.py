"""HTML -> clean text + metadata (stdlib html.parser; trafilatura is used when installed), and claim candidates.

Claim candidates are whole sentences copied from the stored source text, so every quote is verbatim by construction;
the verifier re-checks that anyway. Nothing here is generated text.
"""
from __future__ import annotations

import json
import re
from html.parser import HTMLParser

from .schemas import ClaimCandidate, SourceRecord
from .textutil import content_terms, normalize_space, parse_date, sentences

_SKIP = {"script", "style", "noscript", "svg", "template", "iframe", "form", "button", "select", "head"}
_BOILER = {"nav", "header", "footer", "aside", "menu"}
_BLOCK = {"p", "li", "h1", "h2", "h3", "h4", "h5", "h6", "blockquote", "td", "th", "pre", "dd", "dt", "figcaption",
          "div", "section", "article", "tr", "br", "ul", "ol", "table"}
_VOID = {"br", "img", "meta", "link", "hr", "input", "source", "wbr", "area", "base", "col", "embed", "param", "track"}


class _Page(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.title = ""
        self.meta: dict = {}
        self.canonical = ""
        self.jsonld: list = []
        self.blocks: list = []
        self._skip = 0
        self._boiler = 0
        self._in_title = False
        self._in_head = False
        self._ld = False
        self._ld_buf: list = []
        self._buf: list = []
        self._link_chars = 0
        self._chars = 0
        self._in_a = 0

    def _flush(self):
        text = normalize_space("".join(self._buf))
        if text and not self._boiler:
            link_ratio = self._link_chars / max(1, self._chars)
            if not (link_ratio > 0.6 and len(text) < 200):
                self.blocks.append(text)
        self._buf, self._link_chars, self._chars = [], 0, 0

    def handle_starttag(self, tag, attrs):
        a = {k: (v or "") for k, v in attrs}
        if tag == "head":
            self._in_head = True
        if tag == "title":
            self._in_title = True
        elif tag == "meta":
            key = (a.get("name") or a.get("property") or a.get("itemprop") or "").lower()
            if key and a.get("content"):
                self.meta.setdefault(key, normalize_space(a["content"]))
        elif tag == "link" and "canonical" in a.get("rel", "").lower() and a.get("href"):
            self.canonical = a["href"].strip()
        elif tag == "script" and "ld+json" in a.get("type", "").lower():
            self._ld, self._ld_buf = True, []
            return
        if tag in _SKIP and tag not in _VOID:
            if tag != "head":
                self._skip += 1
            return
        if tag in _BOILER:
            self._flush()
            self._boiler += 1
        if tag in _BLOCK:
            self._flush()
        if tag == "a":
            self._in_a += 1

    def handle_endtag(self, tag):
        if tag == "head":
            self._in_head = False
        if tag == "title":
            self._in_title = False
        if tag == "script" and self._ld:
            self._ld = False
            raw = "".join(self._ld_buf)
            try:
                self.jsonld.append(json.loads(raw))
            except ValueError:
                pass
            return
        if tag in _SKIP:
            if tag != "head" and self._skip:
                self._skip -= 1
            return
        if tag in _BOILER:
            self._flush()
            self._boiler = max(0, self._boiler - 1)
        if tag in _BLOCK:
            self._flush()
        if tag == "a":
            self._in_a = max(0, self._in_a - 1)

    def handle_data(self, data):
        if self._ld:
            self._ld_buf.append(data)
            return
        if self._in_title:
            self.title += data
            return
        if self._skip or self._in_head:
            return
        self._buf.append(data)
        self._chars += len(data)
        if self._in_a:
            self._link_chars += len(data)

    def close(self):
        super().close()
        self._flush()


def _flatten_ld(node):
    if isinstance(node, list):
        for n in node:
            yield from _flatten_ld(n)
    elif isinstance(node, dict):
        yield node
        for v in node.get("@graph", []) if isinstance(node.get("@graph"), list) else []:
            yield from _flatten_ld(v)


def _name(v) -> str:
    if isinstance(v, str):
        return normalize_space(v)
    if isinstance(v, dict):
        return normalize_space(str(v.get("name", "")))
    if isinstance(v, list):
        return ", ".join(x for x in (_name(i) for i in v) if x)
    return ""


def extract_html(html_text: str, url: str = "", max_chars: int = 20000) -> dict:
    """Return {title, text, published_date, authors, publisher, canonical_url, description}. Never raises on bad markup."""
    page = _Page()
    try:
        page.feed(html_text or "")
        page.close()
    except Exception:                                                     # html.parser is tolerant; belt and braces
        pass
    ld = [n for top in page.jsonld for n in _flatten_ld(top)]
    article = next((n for n in ld if str(n.get("@type", "")).lower().endswith(
        ("article", "newsarticle", "blogposting", "scholarlyarticle", "report"))), {})
    m = page.meta
    date_raw = (article.get("datePublished") or m.get("article:published_time") or m.get("citation_publication_date")
                or m.get("date") or m.get("dc.date") or m.get("datepublished") or m.get("pubdate") or "")
    dt = parse_date(date_raw)
    text = "\n\n".join(b for b in page.blocks if len(b) > 1)
    paragraphs, seen = [], set()
    for b in text.split("\n\n"):
        if b not in seen or len(b) > 200:
            seen.add(b)
            paragraphs.append(b)
    clean = "\n\n".join(paragraphs)[:max_chars]
    authors = _name(article.get("author")) or m.get("author") or m.get("citation_author") or ""
    return {
        "title": normalize_space(m.get("og:title") or page.title or article.get("headline") or "")[:300],
        "text": clean,
        "published_date": dt.date().isoformat() if dt else None,
        "authors": [a.strip() for a in authors.split(",") if a.strip()][:8],
        "publisher": _name(article.get("publisher")) or m.get("og:site_name") or None,
        "canonical_url": page.canonical or None,
        "description": m.get("og:description") or m.get("description") or "",
    }


def extract_with_optional_trafilatura(html_text: str, url: str, max_chars: int) -> dict:
    """Prefer trafilatura's main-content extraction when installed; metadata still comes from our parser."""
    info = extract_html(html_text, url, max_chars)
    try:
        import trafilatura                                                # optional
        main = trafilatura.extract(html_text, url=url, include_comments=False, include_tables=False)
        if main and len(main) > 0.5 * len(info["text"]):
            info["text"] = main[:max_chars]
    except Exception:
        pass
    return info


# ----------------------------------------------------------------------------------------- claims
_ASSERT = re.compile(r"\b(is|are|was|were|has|have|had|will|can|could|may|causes?|caused|increased?|decreased?|reduced?|"
                     r"found|show(?:s|ed|n)?|report(?:s|ed)?|estimate[sd]?|announced?|reached|rose|fell|grew|"
                     r"contains?|consists?|means?|leads?|led|results?|resulted|improv(?:e|es|ed)|launched|released|"
                     r"founded|born|died|measured|recorded|approved|banned|requires?|allows?|hit|stood|totall?ed|climbed|jumped|dropped|declined|surged|exceeded|accounts?|accounted)\b", re.I)
_NOISE = re.compile(r"(cookie|subscribe|sign up|newsletter|all rights reserved|click here|privacy policy|terms of (use|service)|"
                    r"advertisement|follow us|share this|read more|log ?in)", re.I)
_NUM = re.compile(r"\d")


def _claim_like(s: str) -> bool:
    n = len(s)
    if n < 40 or n > 420 or s.endswith("?") or _NOISE.search(s):
        return False
    letters = sum(c.isalpha() for c in s)
    if letters < 0.55 * n:
        return False
    return bool(_ASSERT.search(s))


def extract_claims(source: SourceRecord, question: str, limit: int = 6, locator_for=None) -> list:
    """Pick the sentences of a source that best address the question. Quote == sentence == verbatim source text."""
    q = content_terms(question)
    if not q or not source.text:
        return []
    scored = []
    for s in (x for para in source.text.split("\n\n") for x in sentences(para)):
        s = normalize_space(s)
        if not _claim_like(s):
            continue
        terms = content_terms(s)
        hit = len(terms & q)
        if hit == 0 or hit / len(q) < 0.15 and hit < 2:
            continue
        score = hit / len(q) + (0.1 if _NUM.search(s) else 0)
        scored.append((score, s))
    scored.sort(key=lambda t: -t[0])
    out, seen = [], set()
    for _, s in scored:
        key = s.lower()[:80]
        if key in seen:
            continue
        seen.add(key)
        out.append(ClaimCandidate(text=s, quote=s, source=source, locator=locator_for(s) if locator_for else ""))
        if len(out) >= limit:
            break
    return out
