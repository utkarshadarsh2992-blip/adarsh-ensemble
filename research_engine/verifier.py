"""Cross-source claim verification.

Core rules (see docs/ARCHITECTURE.md):
  * Evidence counts per independent LINEAGE UNIT, never per URL or domain. Copies, syndication, wire stories, same-publisher
    pages and quotes of the same origin collapse into one unit.
  * VERIFIED needs >=2 independent, non-hedged, non-stale units, at least one high quality, and no independent contradiction.
  * Quotes must occur verbatim in the stored source text; a claim whose quote cannot be found is dropped, never repaired.
  * confidence is a heuristic score for ordering; it is NOT a calibrated probability.
"""
from __future__ import annotations

import re
from datetime import datetime, timezone

from .config import ResearchConfig
from .quantities import compare, parse_quantities
from .schemas import (ClaimCandidate, ClaimRecord, EvidenceItem, EvidenceRelation, EvidenceState, Gap, SourceRecord,
                      SourceType)
from .textutil import (canonical_url, containment, content_terms, host_of, jaccard, match_form, overlap, parse_date,
                       quote_in_text, registrable_domain, sha256_text, shingles)

HEDGE = re.compile(r"\b(may|might|could|possibly|perhaps|reportedly|allegedly|alleged|suggests?|suggested|appears?|"
                   r"unconfirmed|rumou?rs?|claims?|claimed|believed|likely|probably|potentially|supposedly)\b", re.I)
NEGATION = re.compile(r"\b(not|no|never|neither|nor|false|debunked|denied|denies|incorrect|untrue|myth|without)\b|n't\b", re.I)
WIRE = re.compile(r"^\W*[A-Z][A-Za-z .,/'-]{2,40}\((?:Reuters|AP|AFP|Bloomberg|UPI|PTI|ANI|IANS)\)\s*[-–—:]", re.M)
ORIGIN = re.compile(r"\baccording to (?:a |an |the )?([A-Z][\w&.\- ]{2,40}?)(?:[,.;]| report| study| survey|\s+(?:said|says))")

_OFFICIAL = ("who.int", "un.org", "europa.eu", "nih.gov", "nasa.gov", "cdc.gov", "worldbank.org", "imf.org", "oecd.org",
             "ecb.europa.eu", "nist.gov", "noaa.gov", "census.gov", "ons.gov.uk", "data.gov")
_SCHOLARLY = ("arxiv.org", "doi.org", "nature.com", "science.org", "sciencedirect.com", "springer.com", "wiley.com",
              "ieee.org", "acm.org", "ncbi.nlm.nih.gov", "pubmed.gov", "jstor.org", "plos.org", "cell.com", "thelancet.com",
              "nejm.org", "bmj.com", "semanticscholar.org", "openalex.org", "biorxiv.org", "medrxiv.org", "osf.io")
_PUBLISHERS = ("reuters.com", "apnews.com", "bbc.com", "bbc.co.uk", "nytimes.com", "washingtonpost.com", "theguardian.com",
               "ft.com", "wsj.com", "bloomberg.com", "economist.com", "npr.org", "aljazeera.com", "thehindu.com",
               "indianexpress.com", "hindustantimes.com", "timesofindia.indiatimes.com", "scientificamerican.com",
               "technologyreview.com", "arstechnica.com", "wired.com", "forbes.com", "cnbc.com", "dw.com")
_UGC = ("reddit.com", "quora.com", "medium.com", "twitter.com", "x.com", "facebook.com", "instagram.com", "tiktok.com",
        "youtube.com", "youtu.be", "pinterest.com", "blogspot.com", "wordpress.com", "substack.com", "stackexchange.com",
        "stackoverflow.com", "tumblr.com", "linkedin.com")


def assess_source(source: SourceRecord) -> dict:
    """Heuristic quality tier from domain/type. Returns {score, tier, primary, reasons}. Deliberately transparent."""
    host = host_of(source.url)
    dom = registrable_domain(host)
    reasons: list = []
    st = source.source_type

    def match(table):
        return any(host == d or host.endswith("." + d) for d in table)

    if st is SourceType.YOUTUBE or match(("youtube.com", "youtu.be")):
        score, tier, primary = 0.30, "user_generated_video", False
        reasons.append("YouTube content: speaker is unvetted; analysed from transcript/metadata only")
    elif host.endswith((".gov", ".mil", ".int")) or ".gov." in host or match(_OFFICIAL):
        score, tier, primary = 0.88, "official", True
        reasons.append("government / intergovernmental domain")
    elif match(("arxiv.org", "biorxiv.org", "medrxiv.org", "osf.io")):
        score, tier, primary = 0.70, "preprint", True
        reasons.append("preprint server: not peer reviewed")
    elif st in (SourceType.OPENALEX, SourceType.CROSSREF, SourceType.SEMANTIC_SCHOLAR) or match(_SCHOLARLY):
        score, tier, primary = 0.85, "scholarly", True
        reasons.append("scholarly record / publisher")
    elif host.endswith((".edu", ".ac.uk", ".ac.in", ".edu.au")) or ".edu." in host or ".ac." in host:
        score, tier, primary = 0.70, "academic_institution", True
        reasons.append("academic institution domain")
    elif match(_PUBLISHERS):
        score, tier, primary = 0.62, "news_publisher", False
        reasons.append("established news publisher (secondary source)")
    elif st is SourceType.WIKIPEDIA or match(("wikipedia.org",)):
        score, tier, primary = 0.50, "encyclopedia", False
        reasons.append("tertiary source; citations should be followed")
    elif match(_UGC):
        score, tier, primary = 0.30, "user_generated", False
        reasons.append("user-generated platform")
    else:
        score, tier, primary = 0.45, "web", False
        reasons.append("unclassified web source")
    if not source.published_date:
        reasons.append("no publication date found")
    return {"score": score, "tier": tier, "primary": primary, "reasons": reasons, "domain": dom}


class _UF:
    def __init__(self):
        self.p: dict = {}

    def find(self, x):
        self.p.setdefault(x, x)
        while self.p[x] != x:
            self.p[x] = self.p[self.p[x]]
            x = self.p[x]
        return x

    def union(self, a, b):
        ra, rb = self.find(a), self.find(b)
        if ra != rb:
            self.p[max(ra, rb)] = min(ra, rb)


def lineage_clusters(sources: list, cfg: ResearchConfig) -> dict:
    """url -> lineage id. Same content, near-duplicate text, same registrable domain, or same wire story => same lineage."""
    uf = _UF()
    ids = [canonical_url(s.url) for s in sources]
    for i in ids:
        uf.find(i)
    sh = [shingles(s.text) for s in sources]
    wire = [bool(WIRE.search(s.text[:600])) for s in sources]
    for i in range(len(sources)):
        for j in range(i + 1, len(sources)):
            a, b = sources[i], sources[j]
            same = False
            if a.content_hash and a.content_hash == b.content_hash:
                same = True
            elif registrable_domain(host_of(a.url)) == registrable_domain(host_of(b.url)) and host_of(a.url):
                same = True
            elif sh[i] and sh[j] and min(len(sh[i]), len(sh[j])) >= 8:
                if max(containment(sh[i], sh[j]), containment(sh[j], sh[i])) >= cfg.copy_similarity:
                    same = True
            if not same and wire[i] and wire[j]:
                m1, m2 = WIRE.search(a.text[:600]), WIRE.search(b.text[:600])
                if m1 and m2 and m1.group(0).split("(")[1] == m2.group(0).split("(")[1] and \
                        jaccard(content_terms(a.text[:400]), content_terms(b.text[:400])) > 0.3:
                    same = True
            if same:
                uf.union(ids[i], ids[j])
    return {i: uf.find(i) for i in ids}


class _Member:
    __slots__ = ("cand", "terms", "quants", "hedged", "neg", "ev")

    def __init__(self, cand: ClaimCandidate):
        self.cand = cand
        self.terms = content_terms(cand.text)
        self.quants = parse_quantities(cand.text)
        self.hedged = bool(HEDGE.search(cand.text))
        self.neg = len(NEGATION.findall(cand.text)) % 2 == 1
        self.ev: EvidenceItem | None = None


def _relation(a: _Member, b: _Member, tol: float) -> str:
    """How member b relates to a: agree | conflict | neutral."""
    verdicts = [compare(x, y, tol) for x in a.quants for y in b.quants]
    if "conflict" in verdicts and "agree" not in verdicts:
        return "conflict"
    if "agree" in verdicts:
        return "agree"
    if not a.quants and not b.quants and a.neg != b.neg and overlap(a.terms, b.terms) >= 0.7:
        return "conflict"
    return "neutral"


class Verifier:
    def __init__(self, cfg: ResearchConfig | None = None, now: datetime | None = None):
        self.cfg = cfg or ResearchConfig()
        self.now = now or datetime.now(timezone.utc)

    # ------------------------------------------------------------------ grouping
    def _group(self, members: list) -> list:
        groups: list = []
        for m in members:
            for g in groups:
                rep = g[0]
                ov = overlap(m.terms, rep.terms)
                shared_value = ov >= 0.5 and _relation(rep, m, self.cfg.numeric_tolerance) in ("agree", "conflict")
                if jaccard(m.terms, rep.terms) >= 0.45 or shared_value or \
                        (ov >= 0.75 and min(len(m.terms), len(rep.terms)) >= 4):
                    g.append(m)
                    break
            else:
                groups.append([m])
        return groups

    def _split_values(self, group: list) -> list:
        """Partition a topical group into sub-groups whose members agree with each other; conflicts become separate sides."""
        sides: list = []
        for m in group:
            for side in sides:
                if _relation(side[0], m, self.cfg.numeric_tolerance) != "conflict":
                    side.append(m)
                    break
            else:
                sides.append([m])
        return sides

    # ------------------------------------------------------------------ main
    def verify(self, candidates: list, sources: list, question: str = "", sub_questions=(), time_sensitive: bool = False):
        assess = {canonical_url(s.url): assess_source(s) for s in sources}
        lineage = lineage_clusters(sources, self.cfg)
        text_forms = {canonical_url(s.url): match_form(s.text) for s in sources}
        members = []
        for c in candidates:
            key = canonical_url(c.source.url)
            if key in text_forms and quote_in_text(c.quote, text_forms[key]):
                members.append(_Member(c))
        dropped = len(candidates) - len(members)
        claims: list = []
        for group in self._group(members):
            sides = self._split_values(group)
            for si, side in enumerate(sides):
                others = [m for j, s in enumerate(sides) if j != si for m in s]
                claims.append(self._claim(side, others, assess, lineage, time_sensitive))
        claims = [c for c in claims if c is not None]
        order = {EvidenceState.VERIFIED: 0, EvidenceState.PARTIALLY_VERIFIED: 1, EvidenceState.DISPUTED: 2,
                 EvidenceState.INCONCLUSIVE: 3, EvidenceState.UNVERIFIED: 4}
        claims.sort(key=lambda c: (order[c.state], -c.confidence))
        gaps = self.find_gaps(claims, sources, assess, sub_questions, time_sensitive)
        if dropped:
            gaps.append(Gap("provider_failure", f"{dropped} candidate claim(s) dropped: quote not found verbatim in source text"))
        return claims, gaps, assess

    def _evidence(self, m: _Member, relation, assess, lineage) -> EvidenceItem:
        key = canonical_url(m.cand.source.url)
        return EvidenceItem(source_url=m.cand.source.url, quote=m.cand.quote, relation=relation,
                            quality=assess[key]["score"], published_date=m.cand.source.published_date,
                            quote_valid=True, lineage_id=lineage[key], locator=m.cand.locator)

    def _claim(self, side: list, others: list, assess, lineage, time_sensitive):
        rep = max(side, key=lambda m: (len(m.quants), -len(m.cand.text)))
        ev = [self._evidence(m, EvidenceRelation.SUPPORTS, assess, lineage) for m in side]
        ev += [self._evidence(m, EvidenceRelation.CONTRADICTS, assess, lineage) for m in others]
        # claim-scoped lineage: near-identical quotes or the same named origin collapse even across different domains
        uf = _UF()
        for e in ev:
            uf.union(e.lineage_id, e.lineage_id)
        for i, a in enumerate(ev):
            for b in ev[i + 1:]:
                if jaccard(shingles(a.quote, 4), shingles(b.quote, 4)) >= 0.8:
                    uf.union(a.lineage_id, b.lineage_id)
        all_members = side + others
        origins = {}
        for e, m in zip(ev, all_members):
            om = ORIGIN.search(m.cand.text)
            if om:
                origins.setdefault(om.group(1).strip().lower(), []).append(e.lineage_id)
        for ids in origins.values():                      # two outlets both "according to Acme Institute" => one origin
            for x in ids[1:]:
                uf.union(ids[0], x)
        for e in ev:
            e.lineage_id = uf.find(e.lineage_id)
        sup_ev = [e for e in ev if e.relation is EvidenceRelation.SUPPORTS]
        con_ev = [e for e in ev if e.relation is EvidenceRelation.CONTRADICTS]
        hedged_by_url = {m.cand.source.url: m.hedged for m in all_members}

        def stale(e):
            d = parse_date(e.published_date)
            return bool(time_sensitive and d and (self.now - d).days > self.cfg.stale_after_years * 365.25)

        def units(items):
            u: dict = {}
            for e in items:
                u.setdefault(e.lineage_id, []).append(e)
            return u
        su, cu = units(sup_ev), units(con_ev)
        firm = {k: v for k, v in su.items()
                if not all(hedged_by_url.get(e.source_url) for e in v) and not all(stale(e) for e in v)}
        best = lambda us: max((max(e.quality for e in v) for v in us.values()), default=0.0)
        limits: list = []
        if any(hedged_by_url.get(e.source_url) for e in sup_ev):
            limits.append("some supporting passages use hedged language (may/reportedly/suggests)")
        if any(stale(e) for e in sup_ev):
            limits.append(f"some evidence is older than {self.cfg.stale_after_years:g} years for a time-sensitive question")
        if any(not e.published_date for e in sup_ev):
            limits.append("some sources have no publication date")
        shared = set(su) & set(cu)
        notes = None
        if cu and not (set(cu) - set(su)):
            state = EvidenceState.INCONCLUSIVE
            notes = "contradicting passages trace to the same origin as the supporting ones; sides cannot be separated"
        elif cu and su and any(k not in su for k in cu):
            ind_contra = {k: v for k, v in cu.items() if k not in su}
            if firm and ind_contra:
                state = EvidenceState.DISPUTED
                notes = "independent sources report conflicting values/statements"
            else:
                state = EvidenceState.INCONCLUSIVE
                notes = "conflict present but one side is hedged or stale"
        elif not firm:
            state = EvidenceState.INCONCLUSIVE if su else EvidenceState.UNVERIFIED
            if su:
                notes = "only hedged or stale support"
        elif best(firm) < 0.35:
            state = EvidenceState.UNVERIFIED
            notes = "support comes only from low-reliability sources"
        elif len(firm) >= 2 and best(firm) >= 0.70:
            state = EvidenceState.VERIFIED
        elif len(firm) >= 2 or best(firm) >= 0.70:
            state = EvidenceState.PARTIALLY_VERIFIED
            if len(firm) < 2:
                limits.append("single independent source")
            else:
                limits.append("no high-quality (primary/official/scholarly) source among the independent sources")
        else:
            state = EvidenceState.UNVERIFIED
        if shared:
            limits.append("some evidence appears on both sides of the conflict through a shared origin")
        n_ind = len(firm)
        base = {EvidenceState.VERIFIED: 0.78, EvidenceState.PARTIALLY_VERIFIED: 0.52, EvidenceState.DISPUTED: 0.30,
                EvidenceState.INCONCLUSIVE: 0.22, EvidenceState.UNVERIFIED: 0.12}[state]
        conf = min(0.95, base + 0.04 * max(0, n_ind - 2) + 0.06 * (best(firm) - 0.5 if firm else 0))
        copies = len(sup_ev) - len(su)
        if copies > 0:
            limits.append(f"{copies} additional supporting page(s) are copies/same-origin and were not counted")
        text = rep.cand.text
        return ClaimRecord(text=text, normalized=" ".join(sorted(rep.terms)), evidence=ev, state=state,
                           confidence=round(max(0.0, conf), 2),
                           notes=notes,
                           limitations=limits, independent_sources=n_ind)

    # ------------------------------------------------------------------ gaps
    def find_gaps(self, claims, sources, assess, sub_questions=(), time_sensitive=False) -> list:
        gaps: list = []
        if not sources:
            return [Gap("no_sources", "no readable sources were collected")]
        if not claims:
            gaps.append(Gap("insufficient_evidence", "no verifiable claims could be extracted from the collected sources"))
        for c in claims:
            if c.state is EvidenceState.DISPUTED:
                gaps.append(Gap("conflict", "independent sources disagree", c.text))
            elif c.state in (EvidenceState.UNVERIFIED, EvidenceState.INCONCLUSIVE):
                gaps.append(Gap("insufficient_evidence", c.notes or "not enough independent, firm evidence", c.text))
            elif c.state is EvidenceState.PARTIALLY_VERIFIED:
                gaps.append(Gap("insufficient_evidence", "; ".join(c.limitations) or "partially verified", c.text))
            if c.state in (EvidenceState.VERIFIED, EvidenceState.PARTIALLY_VERIFIED):
                if not any(assess.get(canonical_url(e.source_url), {}).get("primary") for e in c.evidence
                           if e.relation is EvidenceRelation.SUPPORTS):
                    gaps.append(Gap("no_primary_source", "no primary/official/scholarly source among the evidence", c.text))
            if any("older than" in l for l in c.limitations):
                gaps.append(Gap("stale", "evidence may be out of date", c.text))
        covered = [content_terms(c.text) for c in claims]
        for sq in sub_questions:
            t = content_terms(sq)
            if t and not any(len(t & ct) / len(t) >= 0.4 for ct in covered):
                gaps.append(Gap("uncovered_subquestion", sq))
        seen, out = set(), []
        for g in gaps:
            k = (g.kind, g.detail, g.claim)
            if k not in seen:
                seen.add(k)
                out.append(g)
        return out
