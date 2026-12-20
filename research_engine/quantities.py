"""Numbers with units: parse, normalize to base units, and compare conservatively.

Comparison only calls two numbers a conflict when they measure the same thing (same dimension, compatible
context words, same year if both name one). Otherwise they are "incomparable" - a missed conflict is better
than a false one. Currencies are never converted.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

from .textutil import CONTEXT_STOP, stem

SCALES = {"thousand": 1e3, "k": 1e3, "million": 1e6, "m": 1e6, "billion": 1e9, "bn": 1e9, "b": 1e9,
          "trillion": 1e12, "lakh": 1e5, "lakhs": 1e5, "crore": 1e7, "crores": 1e7}
_CUR = {"$": "USD", "€": "EUR", "£": "GBP", "₹": "INR", "¥": "JPY"}
_CUR_WORDS = {"usd": "USD", "dollar": "USD", "dollars": "USD", "eur": "EUR", "euro": "EUR", "euros": "EUR",
              "inr": "INR", "rupee": "INR", "rupees": "INR", "gbp": "GBP"}


def _units() -> dict:
    u: dict = {}

    def add(names, dim, factor):
        for n in names.split():
            u[n] = (dim, factor)
    add("% percent percentage", "pct", 1)
    add("km kilometer kilometers kilometre kilometres", "len", 1000)
    add("m meter meters metre metres", "len", 1)
    add("cm", "len", 0.01)
    add("mm", "len", 0.001)
    add("mi mile miles", "len", 1609.344)
    add("ft foot feet", "len", 0.3048)
    add("kg kilogram kilograms", "mass", 1)
    add("g gram grams", "mass", 0.001)
    add("mg", "mass", 1e-6)
    add("lb lbs pound pounds", "mass", 0.45359237)
    add("s sec secs second seconds", "time", 1)
    add("min mins minute minutes", "time", 60)
    add("h hr hrs hour hours", "time", 3600)
    add("day days", "time", 86400)
    add("week weeks", "time", 604800)
    add("month months", "time", 2629746)
    add("year years yr yrs", "time", 31557600)
    add("tb", "data", 1e12)
    add("gb", "data", 1e9)
    add("mb", "data", 1e6)
    add("kb", "data", 1e3)
    add("byte bytes", "data", 1)
    return u


UNITS = _units()
_ATTACHED_ONLY = {"s", "m", "g", "h", "b", "k"}   # single letters count only when glued to the number ("5km", "30s")
_APPROX = re.compile(r"(?i)\b(about|approximately|approx|around|roughly|nearly|almost|over|under|more than|less than|"
                     r"at least|at most|up to|some|estimated)\b|~")
_NUM = r"\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?"
_RE = re.compile(rf"(?P<cur>[$€£₹¥])?\s?(?P<num>{_NUM})(?:\s?(?:-|–|—|to)\s?[$€£₹¥]?(?P<num2>{_NUM}))?")
_TAIL = re.compile(r"(\s*)(%|°\s?[CcFf]\b|[A-Za-z]+)")


@dataclass
class Quantity:
    lo: float
    hi: float
    dim: str
    raw: str
    approx: bool = False
    year: int | None = None
    context: frozenset = field(default_factory=frozenset)

    @property
    def value(self) -> float:
        return (self.lo + self.hi) / 2


def _f(s: str) -> float:
    return float(s.replace(",", ""))


def _to_base(value: float, unit: str) -> tuple[float, str] | None:
    if unit in ("°c", "°f"):
        return (value + 273.15 if unit == "°c" else (value - 32) * 5 / 9 + 273.15), "temp"
    dim, factor = UNITS[unit]
    return value * factor, dim


def years_in(text: str) -> set:
    return {int(y) for y in re.findall(r"(?<!\d)(?<!\d,)(?<!\d\.)(1[89]\d\d|20\d\d|21\d\d)(?!\d)(?!,\d)(?!\.\d)", text)}


def parse_quantities(text: str) -> list[Quantity]:
    out: list[Quantity] = []
    for m in _RE.finditer(text):
        s, e = m.span("num")
        prev = text[s - 1] if s else " "
        if prev.isalpha() or (prev == "-" and s > 1 and text[s - 2].isalpha()) or prev in "/:._":
            continue                                             # H2O, COVID-19, dates, ratios, identifiers
        end = m.end()
        if end < len(text) and text[end] in "/:":
            continue
        low, high = _f(m.group("num")), _f(m.group("num2") or m.group("num"))
        cur = _CUR.get(m.group("cur") or "")
        rest, scale, unit = text[end:end + 40], 1.0, None
        t1 = _TAIL.match(rest)
        if t1:
            tok, attached = t1.group(2).lower().replace(" ", ""), not t1.group(1)
            if tok in SCALES and (len(tok) > 1 or attached or cur):
                scale = SCALES[tok]
                t2 = _TAIL.match(rest[t1.end():])
                tok2 = t2.group(2).lower().replace(" ", "") if t2 else ""
                tok = tok2 if tok2 else ""
                attached = bool(t2) and not t2.group(1)
                if tok in SCALES:
                    tok = ""
            if tok in _CUR_WORDS and not cur:
                cur = _CUR_WORDS[tok]
            elif tok in ("°c", "°f") or (tok in UNITS and (tok not in _ATTACHED_ONLY or attached)):
                unit = tok
        if low == high and scale == 1.0 and unit is None and cur is None and "," not in m.group("num") \
                and float(low).is_integer() and 1800 <= low <= 2100:
            continue                                             # a year, not a quantity
        lo, hi = low * scale, high * scale
        if cur:
            dim = f"cur:{cur}"
        elif unit:
            conv = _to_base(lo, unit)
            lo_b, dim = conv
            hi_b = _to_base(hi, unit)[0]
            lo, hi = lo_b, hi_b
        else:
            dim = "count"
        window_before, window_after = text[max(0, s - 60):s], text[end:end + 60]
        ctx = [stem(w) for w in re.findall(r"[a-z]{3,}", window_before.lower())[-4:]
               + re.findall(r"[a-z]{3,}", window_after.lower())[:4]]
        drop = set(UNITS) | set(SCALES) | set(_CUR_WORDS) | {"percent", "per", "cent"}
        ctx = frozenset(w for w in ctx if w not in CONTEXT_STOP and w not in drop and len(w) > 2)
        near = years_in(text[max(0, s - 40):end + 40])
        out.append(Quantity(lo, hi, dim, m.group(0).strip(), bool(_APPROX.search(window_before[-24:])),
                            next(iter(near)) if len(near) == 1 else None, ctx))
    return out


def compare(a: Quantity, b: Quantity, tol: float = 0.10) -> str:
    """'agree' | 'conflict' | 'incomparable'."""
    if a.dim != b.dim or a.dim == "count" and not (a.context and b.context):
        return "incomparable"
    if a.context and b.context and len(a.context & b.context) / min(len(a.context), len(b.context)) < 0.5:
        return "incomparable"                 # e.g. "improvement in accuracy" vs "improvement in speed"
    if a.year and b.year and a.year != b.year:
        return "incomparable"                 # different time scope
    t = tol * 2 if (a.approx or b.approx) else tol
    gap = max(b.lo - a.hi, a.lo - b.hi, 0.0)
    denom = max(abs(a.lo), abs(a.hi), abs(b.lo), abs(b.hi))
    if denom == 0 or gap == 0:
        return "agree"
    if a.dim == "pct" and gap < 1.0:
        return "agree"                        # rounding noise at small percentages
    return "agree" if gap / denom <= t else "conflict"
