"""Text helpers: URLs, dates, sentences, term sets, shingles, quote matching. Pure functions, stdlib only."""
from __future__ import annotations

import email.utils
import hashlib
import re
import unicodedata
import urllib.parse
import zlib
from datetime import datetime, timezone

STOP = frozenset(
    "a about above after again all also am an and any are as at be because been before being below between both but by "
    "can cannot could did do does doing down during each few for from further had has have having he her here hers him his "
    "how i if in into is it its itself just me more most my no nor not now of off on once only or other our out over own "
    "same she should so some such than that the their them then there these they this those through to too under until up "
    "very was we were what when where which while who whom why will with would you your yours".split())
# words that carry no information about WHAT is being measured
CONTEXT_STOP = STOP | frozenset(
    "showed shown found reported estimated according said says approximately roughly nearly almost around study percent "
    "per cent rate total number amount level overall average new year years".split()) - {"rate", "total", "number", "level"}
_ABBR = {"mr", "mrs", "ms", "dr", "prof", "sr", "jr", "vs", "etc", "e.g", "i.e", "fig", "no", "inc", "ltd", "co",
         "st", "u.s", "u.k", "approx", "cf", "al", "ca"}
_TRANS = str.maketrans({"\u2018": "'", "\u2019": "'", "\u201c": '"', "\u201d": '"', "\u2013": "-", "\u2014": "-",
                        "\u00a0": " ", "\u200b": "", "\u200c": "", "\u200d": "", "\ufeff": ""})
_TRACKING = {"fbclid", "gclid", "mc_cid", "mc_eid", "igshid", "ref_src", "msclkid", "yclid"}
_SECOND_LEVEL = {"co", "com", "org", "net", "ac", "gov", "edu", "go", "ne", "or", "nic", "gob"}


def normalize_space(text: str) -> str:
    return re.sub(r"\s+", " ", str(text or "")).strip()


def match_form(text: str) -> str:
    """Canonical form for quote comparison: NFKC, typographic quotes/dashes flattened, whitespace collapsed."""
    return normalize_space(unicodedata.normalize("NFKC", str(text or "")).translate(_TRANS))


def quote_in_text(quote: str, text_match: str) -> bool:
    """True when quote occurs verbatim in text (both already passed through match_form for the text)."""
    q = match_form(quote)
    return len(q) >= 12 and q in text_match


def sha256_text(text: str) -> str:
    return hashlib.sha256(str(text).encode("utf-8", errors="ignore")).hexdigest()


def canonical_url(url: str) -> str:
    p = urllib.parse.urlsplit(str(url).strip())
    host = (p.hostname or "").lower()
    if host.startswith("www."):
        host = host[4:]
    port = p.port
    if port and not ((p.scheme == "http" and port == 80) or (p.scheme == "https" and port == 443)):
        host += f":{port}"
    query = sorted((k, v) for k, v in urllib.parse.parse_qsl(p.query, keep_blank_values=True)
                   if not k.lower().startswith("utm_") and k.lower() not in _TRACKING)
    path = p.path.rstrip("/") or "/"
    return urllib.parse.urlunsplit((p.scheme.lower(), host, path, urllib.parse.urlencode(query), ""))


def host_of(url: str) -> str:
    h = (urllib.parse.urlsplit(str(url)).hostname or "").lower()
    return h[4:] if h.startswith("www.") else h


def registrable_domain(host: str) -> str:
    """Heuristic eTLD+1 without a public-suffix list: handles the common two-level suffixes (co.uk, gov.in, ...)."""
    labels = [l for l in host.lower().strip(".").split(".") if l]
    if len(labels) <= 2:
        return ".".join(labels)
    if len(labels[-1]) == 2 and labels[-2] in _SECOND_LEVEL:
        return ".".join(labels[-3:])
    return ".".join(labels[-2:])


_MONTHS = {m: i for i, m in enumerate(
    "january february march april may june july august september october november december".split(), 1)}
_MONTHS.update({k[:3]: v for k, v in list(_MONTHS.items())})


def parse_date(value) -> datetime | None:
    """Best-effort publication-date parser; returns an aware UTC datetime or None (never guesses)."""
    if not value:
        return None
    s = str(value).strip()
    dt = None
    try:
        if re.fullmatch(r"\d{8}", s):
            dt = datetime(int(s[:4]), int(s[4:6]), int(s[6:]))
        elif re.fullmatch(r"\d{4}", s):
            dt = datetime(int(s), 1, 1)
        elif re.fullmatch(r"\d{4}-\d{2}", s):
            dt = datetime(int(s[:4]), int(s[5:]), 1)
        else:
            try:
                dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
            except ValueError:
                m = re.search(r"([A-Za-z]{3,9})\.? (\d{1,2}),? (\d{4})", s) or None
                if m and m.group(1).lower() in _MONTHS:
                    dt = datetime(int(m.group(3)), _MONTHS[m.group(1).lower()], int(m.group(2)))
                else:
                    m = re.search(r"(\d{1,2}) ([A-Za-z]{3,9})\.?,? (\d{4})", s)
                    if m and m.group(2).lower() in _MONTHS:
                        dt = datetime(int(m.group(3)), _MONTHS[m.group(2).lower()], int(m.group(1)))
                    else:
                        dt = email.utils.parsedate_to_datetime(s)
    except (ValueError, TypeError, IndexError, OverflowError):
        return None
    if dt is None or not (1900 <= dt.year <= 2200):
        return None
    return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt.astimezone(timezone.utc)


def stem(word: str) -> str:
    if len(word) <= 3:
        return word
    for suf, rep in (("ies", "y"), ("ing", ""), ("ed", ""), ("es", ""), ("s", "")):
        if word.endswith(suf) and len(word) - len(suf) >= 3:
            if suf == "s" and word.endswith(("ss", "us", "is")):
                continue
            return word[:-len(suf)] + rep
    return word


def words(text: str) -> list[str]:
    return re.findall(r"[a-z][a-z'\-]*", unicodedata.normalize("NFKD", str(text)).lower())


def content_terms(text: str, stop=STOP) -> frozenset:
    return frozenset(stem(w.strip("'-")) for w in words(text) if len(w) > 2 and w not in stop)


def jaccard(a, b) -> float:
    return len(a & b) / len(a | b) if a and b else 0.0


def overlap(a, b) -> float:
    """Overlap coefficient: |a&b| / min(|a|,|b|)."""
    return len(a & b) / min(len(a), len(b)) if a and b else 0.0


def shingles(text: str, n: int = 5, limit_chars: int = 60_000) -> frozenset:
    w = re.findall(r"[a-z0-9]+", str(text)[:limit_chars].lower())
    if len(w) < n:
        return frozenset([zlib.crc32(" ".join(w).encode())]) if w else frozenset()
    return frozenset(zlib.crc32(" ".join(w[i:i + n]).encode()) for i in range(len(w) - n + 1))


def containment(a: frozenset, b: frozenset) -> float:
    """Share of a's shingles that also appear in b."""
    return len(a & b) / len(a) if a else 0.0


def sentences(text: str) -> list[str]:
    text = normalize_space(text)
    parts = re.split(r"(?<=[.!?])[\"')\]]*\s+(?=[\"'(\[]?[A-Z0-9])", text)
    out: list[str] = []
    for part in parts:
        if out:
            last = out[-1].split()[-1].lower().rstrip(".") if out[-1].split() else ""
            if last in _ABBR or re.fullmatch(r"[a-z]", last):
                out[-1] += " " + part
                continue
        out.append(part)
    return out


def md_escape(text: str, limit: int = 0) -> str:
    """Neutralize Markdown/HTML in untrusted text before it goes into a report."""
    s = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", "", normalize_space(text))
    if limit and len(s) > limit:
        s = s[:limit].rstrip() + "…"
    s = s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    return re.sub(r"([\\`*_\[\]|])", r"\\\1", s)
