"""Heuristic research planner (no model needed). An optional LLM hook may refine it; failures fall back silently."""
from __future__ import annotations

import re

from .config import Budget, Depth
from .schemas import Gap, ResearchPlan
from .textutil import content_terms, normalize_space

_TIME = re.compile(r"\b(latest|current(ly)?|today|now|recent(ly)?|this (year|month|week)|newest|20[2-9]\d|price|ceo|president|"
                   r"prime minister|record|ranking|version|release)\b", re.I)
_ACADEMIC = re.compile(r"\b(study|studies|paper|papers|research|meta-analysis|clinical|trial|literature|evidence|mechanism|"
                       r"peer.reviewed|arxiv|journal)\b", re.I)
_COMPARE = re.compile(r"\b(vs\.?|versus|compare|compared|difference between|better than)\b", re.I)
_AND = re.compile(r"\s*(?:,|;|\band\b)\s*(?=(?:what|how|why|who|when|where|which|is|are|does|do)\b)", re.I)


def classify(question: str) -> str:
    if _ACADEMIC.search(question):
        return "academic"
    return "general"


def make_plan(question: str, depth, budget: Budget, note: str | None = None) -> ResearchPlan:
    q = normalize_space(question)
    depth = Depth.parse(depth)
    kind = "academic" if depth is Depth.ACADEMIC else classify(q)
    subs = [normalize_space(x).strip(" ,;?") + "?" for x in _AND.split(q) if len(x.strip()) > 8] or [q]
    if _COMPARE.search(q):
        head = re.sub(r"(?i)^(compare|difference between)\s+", "", subs[0].rstrip("?"))
        head = re.split(r"\b(?:in|for|during) (?:19|20)\d\d\b|,", head)[0]
        for p in re.split(r"\b(?:vs\.?|versus|compared (?:to|with)|and)\b", head):
            if len(p.strip()) > 2:
                subs.append(f"What are the key facts about {p.strip()}?")
    queries = [q.rstrip("?")]
    key = " ".join(sorted(content_terms(q), key=len, reverse=True)[:5])
    if key and key not in queries:
        queries.append(key)
    for s in subs[1:]:
        queries.append(s.rstrip("?"))
    if kind == "academic":
        queries.append(f"{key} systematic review")
    ts = bool(_TIME.search(q))
    if ts and "latest" not in q.lower():
        queries.append(f"{q.rstrip('?')} latest")
    seen, qs = set(), []
    for x in queries:
        if x.lower() not in seen:
            seen.add(x.lower())
            qs.append(x)
    return ResearchPlan(intent=q, sub_questions=list(dict.fromkeys(subs))[:6], search_queries=qs[:budget.max_queries],
                        youtube_queries=[q.rstrip("?")] if budget.max_videos else [],
                        source_preferences=["gov", "edu", "arxiv"] if kind == "academic" else [],
                        depth=depth.value, time_sensitive=ts, notes=note or kind)


def replan(plan: ResearchPlan, gaps: list, budget: Budget, tried: set) -> list:
    """New search queries aimed at the gaps found so far (never repeats a tried query)."""
    out = []
    for g in gaps:
        if not isinstance(g, Gap):
            continue
        base = g.claim or g.detail
        terms = " ".join(sorted(content_terms(base), key=len, reverse=True)[:6])
        if not terms:
            continue
        if g.kind == "uncovered_subquestion":
            out.append(g.detail.rstrip("?"))
        elif g.kind == "conflict":
            out.append(f"{terms} official statistics")
        elif g.kind == "no_primary_source":
            out.append(f"{terms} official report OR study")
        elif g.kind == "insufficient_evidence":
            out.append(f"{terms} independent confirmation")
        elif g.kind == "stale":
            out.append(f"{terms} latest data")
    fresh = []
    for q in out:
        if q.lower() not in tried and q.lower() not in {x.lower() for x in fresh}:
            fresh.append(q)
    return fresh[:max(1, budget.max_queries // 2)]
