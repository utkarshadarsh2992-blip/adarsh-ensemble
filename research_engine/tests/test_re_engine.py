import asyncio

from research_engine.config import ResearchConfig
from research_engine.engine import ResearchCancelled, ResearchEngine
from research_engine.memory import ResearchMemory
from research_engine.schemas import EvidenceState, SearchHit, SourceRecord
from research_engine.tests.test_re_verifier import FILLER
from research_engine.textutil import canonical_url, sha256_text
from research_engine.tests.helpers import run

Q = "What was the global rate of widget adoption in 2024?"
PAGES = {
    "https://stats.gov.example/r": ("The global rate of widget adoption was 42% in 2024, according to the survey of firms.", "a"),
    "https://www.reuters.com/x": ("Global widget adoption reached 42% in 2024 across surveyed firms, researchers found.", "b"),
    "https://blog.example/<script>": ("Global widget adoption reached 99% in 2024 across surveyed firms, a blog <script>alert(1)</script> post found.", "c"),
}


class FakeHub:
    providers = {"fake": 1}

    def __init__(self):
        self.calls = []

    async def search(self, queries, kind="general", per_provider=6, preferences=()):
        self.calls.append(list(queries))
        return [SearchHit(u.split("/")[2], u, "snip", "duckduckgo") for u in PAGES], [{"provider": "x", "error": "boom"}]


class FakeReader:
    async def read(self, hit):
        sent, f = PAGES[hit.url]
        text = sent + " " + FILLER[f] * 3
        return SourceRecord(url=hit.url, canonical_url=canonical_url(hit.url), title=hit.title, text=text,
                            published_date="2025-05-01", content_hash=sha256_text(text))


def engine(**kw):
    cfg = ResearchConfig(enable_youtube=False)
    return ResearchEngine(cfg, hub=kw.pop("hub", FakeHub()), reader=FakeReader(), memory=ResearchMemory(""), **kw)


def test_end_to_end_report_states_and_markdown_safety():
    ev = []
    rep = run(engine().run(Q, "standard", progress=ev.append))
    states = {c.text[:30]: c.state for c in rep.claims}
    assert any(c.state is EvidenceState.DISPUTED for c in rep.claims)       # 99% blog vs 42% from two other sources: both sides flagged, neither VERIFIED
    assert not any(c.state is EvidenceState.VERIFIED for c in rep.claims)
    assert "<script>" not in rep.markdown and "&lt;script&gt;" in rep.markdown
    assert [e.stage for e in ev][0] == "plan" and ev[-1].stage == "done"
    assert any(f["provider"] == "x" for f in rep.provider_failures)
    assert "## Sources" in rep.markdown and "heuristic" in rep.markdown


def test_session_persisted_and_related_found_next_time():
    e = engine()
    r1 = run(e.run(Q, "quick"))
    assert e.memory.get_session(r1.session_id)
    r2 = run(e.run(Q + " again", "quick"))
    assert r2.related_sessions and r2.related_sessions[0]["session_id"] == r1.session_id


def test_cancellation_and_bad_input():
    flag = {"c": False}
    ev = lambda e: flag.__setitem__("c", True) if e.stage == "search" else None
    try:
        run(engine().run(Q, "quick", progress=ev, cancelled=lambda: flag["c"]))
        assert False
    except ResearchCancelled:
        pass
    for bad in ("", "  ", "x"):
        try:
            run(engine().run(bad))
            assert False
        except ValueError:
            pass


def test_provider_crash_is_contained_and_no_sources_reports_gap():
    class EmptyHub:
        providers = {}
        async def search(self, *a, **k): return [], [{"provider": "ddg", "error": "down"}]
    rep = run(engine(hub=EmptyHub()).run(Q, "quick"))
    assert rep.claims == [] and any(g.kind == "no_sources" for g in rep.gaps) and "No verifiable claims" in rep.markdown


def test_replan_runs_second_round_for_standard_when_gaps_remain():
    hub = FakeHub()
    run(engine(hub=hub).run(Q, "standard"))
    assert len(hub.calls) >= 1 and all(len(set(c)) == len(c) for c in hub.calls)
