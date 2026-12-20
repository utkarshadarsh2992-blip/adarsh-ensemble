"""Markdown report. Every fact comes from a stored source quote; all untrusted text is escaped."""
from __future__ import annotations

from .schemas import EvidenceRelation, EvidenceState, ResearchReport
from .textutil import canonical_url, md_escape

_ORDER = [EvidenceState.VERIFIED, EvidenceState.PARTIALLY_VERIFIED, EvidenceState.DISPUTED,
          EvidenceState.INCONCLUSIVE, EvidenceState.UNVERIFIED]
_LABEL = {EvidenceState.VERIFIED: "Verified", EvidenceState.PARTIALLY_VERIFIED: "Partially verified",
          EvidenceState.DISPUTED: "Disputed", EvidenceState.INCONCLUSIVE: "Inconclusive", EvidenceState.UNVERIFIED: "Unverified"}


def build_markdown(rep: ResearchReport) -> str:
    idx = {}
    for s in rep.sources:
        idx.setdefault(canonical_url(s.url), len(idx) + 1)
    for v in rep.videos:
        idx.setdefault(canonical_url(v.url), len(idx) + 1)
    L = [f"# Research report: {md_escape(rep.question, 300)}", "",
         f"*Depth:* {rep.depth} · *Generated:* {rep.generated_at} · *Sources read:* {sum(1 for s in rep.sources if s.accessible)}"
         f" of {len(rep.sources)} · *Claims:* {len(rep.claims)}", ""]
    counts = {st: sum(1 for c in rep.claims if c.state is st) for st in _ORDER}
    L += ["## Summary", ""]
    if not rep.claims:
        L.append("No verifiable claims could be established from the sources that were accessible. See *Gaps* below.")
    else:
        L.append(" · ".join(f"{_LABEL[s]}: {n}" for s, n in counts.items() if n))
        top = [c for c in rep.claims if c.state in (EvidenceState.VERIFIED, EvidenceState.PARTIALLY_VERIFIED)][:3]
        if top:
            L += ["", "Best-supported findings (each is a quotation-backed statement from the cited sources):", ""]
            L += [f"- {md_escape(c.text, 300)} ({_LABEL[c.state]})" for c in top]
    L += ["", "> Evidence states describe how many *independent* sources support a statement. Confidence figures are heuristic"
          " ordering scores, not probabilities. Copies and syndicated text are counted once.", "", "## Claims and evidence", ""]
    n = 0
    for st in _ORDER:
        for c in (x for x in rep.claims if x.state is st):
            n += 1
            L += [f"### {n}. {md_escape(c.text, 300)}", "",
                  f"**{_LABEL[st]}** · independent sources: {c.independent_sources} · heuristic confidence: {c.confidence:.2f}"]
            if c.notes:
                L.append(f"\n*Note:* {md_escape(c.notes, 300)}")
            for lim in c.limitations:
                L.append(f"- Limitation: {md_escape(lim, 250)}")
            L.append("")
            for e in c.evidence:
                tag = "supports" if e.relation is EvidenceRelation.SUPPORTS else "contradicts"
                ref = idx.get(canonical_url(e.source_url), "?")
                loc = f" ({md_escape(e.locator)})" if e.locator else ""
                L.append(f"- [{ref}]{loc} *{tag}*: “{md_escape(e.quote, 350)}”")
            L.append("")
    if rep.gaps:
        L += ["## Gaps and follow-ups", ""]
        for g in rep.gaps:
            extra = f" — re: {md_escape(g.claim, 120)}" if g.claim else ""
            L.append(f"- **{md_escape(g.kind)}**: {md_escape(g.detail, 250)}{extra}")
        L.append("")
    if rep.related_sessions:
        L += ["## Earlier related research", ""]
        L += [f"- {md_escape(r['question'], 150)} (session `{md_escape(r['session_id'])}`, {md_escape(r['created_at'], 30)})"
              for r in rep.related_sessions]
        L.append("")
    if rep.videos:
        L += ["## Videos", ""]
        for v in rep.videos:
            lvl = ("transcript text only — the video itself was not watched" if v.analysis_level == "transcript"
                   else "metadata only — no transcript was available, so no video content was analysed")
            L.append(f"- [{idx.get(canonical_url(v.url), '?')}] {md_escape(v.title or v.video_id, 150)} — {md_escape(v.channel or 'unknown channel', 80)}: {lvl}")
        L.append("")
    L += ["## Sources", ""]
    for s in rep.sources:
        a = rep.assessments.get(canonical_url(s.url), {})
        meta = f"tier: {a.get('tier', '?')}" + (f", published {s.published_date}" if s.published_date else ", undated")
        status = "" if s.accessible else f" — NOT READ: {md_escape(s.error or 'unavailable', 120)}"
        L.append(f"{idx[canonical_url(s.url)]}. {md_escape(s.title or s.url, 150)} — {md_escape(s.url, 300)} ({meta}; accessed {s.accessed_at}){status}")
    for v in rep.videos:
        L.append(f"{idx[canonical_url(v.url)]}. {md_escape(v.title or v.video_id, 150)} — {md_escape(v.url)} (YouTube, low reliability tier; {v.analysis_level})")
    if rep.provider_failures:
        L += ["", "## Provider problems", ""]
        for f in rep.provider_failures[:20]:
            L.append(f"- {md_escape(str(f.get('provider')))}: {md_escape(str(f.get('error')), 160)}")
    L += ["", "## Method", "", md_escape(rep.method_notes, 1500) or "Heuristic planning, free search providers, sentence-level claim extraction,"
          " lineage-aware cross-source verification.", ""]
    return "\n".join(L)
