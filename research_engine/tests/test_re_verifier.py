"""Verification rules: independence, copies, conflicts, quote validation, hedging, staleness."""
from datetime import datetime, timezone

from research_engine.config import ResearchConfig
from research_engine.extractor import extract_claims
from research_engine.schemas import ClaimCandidate, EvidenceRelation, EvidenceState as S, SourceRecord, SourceType
from research_engine.textutil import canonical_url, sha256_text
from research_engine.verifier import Verifier, assess_source, lineage_clusters

NOW = datetime(2026, 12, 1, tzinfo=timezone.utc)
Q = "What was the global rate of widget adoption in 2024?"
FILLER = {
    "a": "The report was compiled by analysts over several quarters of interviews. ",
    "b": "Separate researchers documented the supply chain across three continents in detail. ",
    "c": "A university team replicated the survey design using independent panels of respondents. ",
    "d": "Editors at the magazine commissioned original fieldwork in coastal districts last spring. ",
}


def src(url, sentence, filler="a", date="2025-06-01", stype=SourceType.WEB):
    text = sentence + " " + FILLER[filler] * 3
    return SourceRecord(url=url, canonical_url=canonical_url(url), title="t", text=text, published_date=date,
                        content_hash=sha256_text(text), source_type=stype)


def cands(*sources, question=Q):
    out = []
    for s in sources:
        out += extract_claims(s, question)
    return out


def run(sources, question=Q, **kw):
    return Verifier(ResearchConfig(), now=NOW).verify(cands(*sources, question=question), sources, question, **kw)


def only(claims):
    assert len(claims) == 1, [c.text for c in claims]
    return claims[0]


S42 = "The global rate of widget adoption was 42% in 2024, according to the survey of firms."


def test_two_independent_sources_one_official_is_verified():
    claims, gaps, _ = run([src("https://stats.gov.example/r", S42, "a"),
                           src("https://www.reuters.com/x", "Global widget adoption reached 42% in 2024 across surveyed firms, researchers found.", "b")])
    c = only(claims)
    assert c.state is S.VERIFIED and c.independent_sources == 2 and c.confidence <= 0.95


def test_many_repeats_of_one_origin_never_verify():
    text = "The global rate of widget adoption was 42% in 2024 according to the Acme Institute, researchers said."
    srcs = [src(f"https://site{i}.example/p", text, "a") for i in range(4)]       # identical wording, 4 domains
    c = only(run(srcs)[0])
    assert c.state is not S.VERIFIED and c.independent_sources == 1
    assert any("copies" in l or "same-origin" in l for l in c.limitations)


def test_same_publisher_two_pages_count_once():
    a = src("https://news.example.com/a", S42, "a")
    b = src("https://www.example.com/b", "Widget adoption worldwide came to 42% in 2024 in the survey of firms.", "b")
    c = only(run([a, b])[0])
    assert c.independent_sources == 1 and c.state is not S.VERIFIED


def test_two_low_quality_independent_sources_are_partial_at_most():
    a = src("https://blog-one.example/p", S42, "a")
    b = src("https://other-blog.example/q", "Worldwide widget adoption reached 42% in 2024 per the firm survey.", "c")
    c = only(run([a, b])[0])
    assert c.state is S.PARTIALLY_VERIFIED


def test_single_high_quality_source_is_partial():
    c = only(run([src("https://www.nih.gov/r", S42)])[0])
    assert c.state is S.PARTIALLY_VERIFIED and any("single independent" in l for l in c.limitations)


def test_single_low_quality_source_unverified_and_youtube_never_verifies():
    c = only(run([src("https://blog.example/p", S42)])[0])
    assert c.state is S.UNVERIFIED
    yt = [src("https://www.youtube.com/watch?v=a", S42, "a", stype=SourceType.YOUTUBE),
          src("https://www.youtube.com/watch?v=b", "Widget adoption worldwide was 42% in 2024 per the survey of firms.", "c", stype=SourceType.YOUTUBE)]
    claims, _, _ = run(yt)
    assert all(c.state in (S.UNVERIFIED, S.INCONCLUSIVE) for c in claims)


def test_independent_conflict_is_disputed_not_verified():
    claims, gaps, _ = run([src("https://stats.gov.example/r", S42, "a"),
                           src("https://www.reuters.com/x", "Global widget adoption reached 42% in 2024 across surveyed firms, researchers found.", "b"),
                           src("https://university.edu/p", "The global rate of widget adoption was 80% in 2024, the university survey of firms showed.", "c")])
    assert any(c.state is S.DISPUTED for c in claims)
    disputed = [c for c in claims if c.state is S.DISPUTED]
    assert any(e.relation is EvidenceRelation.CONTRADICTS for e in disputed[0].evidence)
    assert any(g.kind == "conflict" for g in gaps)


def test_different_years_are_not_a_conflict():
    claims, _, _ = run([src("https://stats.gov.example/r", S42, "a"),
                        src("https://university.edu/p", "The global rate of widget adoption was 80% in 2019, the university survey of firms showed.", "c")])
    assert not any(c.state is S.DISPUTED for c in claims)


def test_hedged_only_support_is_inconclusive():
    claims, _, _ = run([src("https://www.reuters.com/a", "The global rate of widget adoption may have been 42% in 2024, a survey of firms suggests.", "a"),
                        src("https://www.bbc.com/b", "Widget adoption worldwide might have reached 42% in 2024, according to a firm survey, reportedly.", "b")])
    assert all(c.state is not S.VERIFIED for c in claims)


def test_stale_evidence_for_time_sensitive_question_is_not_verified():
    claims, gaps, _ = run([src("https://stats.gov.example/r", S42, "a", date="2018-01-01"),
                           src("https://www.reuters.com/x", "Global widget adoption reached 42% in 2024 across surveyed firms, researchers found.", "b", date="2018-02-01")],
                          time_sensitive=True)
    assert all(c.state is not S.VERIFIED for c in claims)
    assert any(g.kind == "stale" for g in gaps) or any(c.state is S.INCONCLUSIVE for c in claims)


def test_quote_not_in_source_is_dropped_never_fabricated():
    s = src("https://stats.gov.example/r", S42)
    bad = ClaimCandidate(text="Widget adoption was 99% in 2024 according to a survey of firms.",
                         quote="Widget adoption was 99% in 2024 according to a survey of firms.", source=s)
    claims, gaps, _ = Verifier(ResearchConfig(), now=NOW).verify([bad], [s], Q)
    assert claims == [] and any("dropped" in g.detail for g in gaps)


def test_quote_matching_tolerates_whitespace_and_curly_quotes():
    s = src("https://stats.gov.example/r", "The \u201cglobal rate\u201d  of widget adoption was 42% in 2024, according to the survey.")
    cand = ClaimCandidate(text='The "global rate" of widget adoption was 42% in 2024, according to the survey.',
                          quote='The "global rate" of widget adoption was 42% in 2024, according to the survey.', source=s)
    claims, _, _ = Verifier(ResearchConfig(), now=NOW).verify([cand], [s], Q)
    assert len(claims) == 1


def test_wire_story_on_two_domains_is_one_lineage():
    wire = "LONDON (Reuters) - The global rate of widget adoption was 42% in 2024, a survey of firms showed on Monday."
    a = src("https://paper-one.example/a", wire, "a")
    b = src("https://paper-two.example/b", wire.replace("showed on Monday", "showed this week"), "a")
    lin = lineage_clusters([a, b], ResearchConfig())
    assert len(set(lin.values())) == 1


def test_assess_source_tiers():
    mk = lambda u, t=SourceType.WEB: assess_source(SourceRecord(url=u, canonical_url=u, source_type=t, published_date="2025-01-01"))
    assert mk("https://www.cdc.gov/x")["tier"] == "official" and mk("https://www.cdc.gov/x")["primary"]
    assert mk("https://arxiv.org/abs/1")["tier"] == "preprint"
    assert mk("https://www.youtube.com/watch?v=1")["score"] <= 0.3
    assert mk("https://en.wikipedia.org/wiki/X", SourceType.WIKIPEDIA)["score"] < mk("https://www.bbc.com/x")["score"]
    assert mk("https://random.example/x")["score"] == 0.45


def test_uncovered_subquestion_gap_and_no_sources_gap():
    claims, gaps, _ = run([src("https://stats.gov.example/r", S42)], sub_questions=["What are the health effects of lithium mining?"])
    assert any(g.kind == "uncovered_subquestion" for g in gaps)
    assert Verifier().verify([], [], Q)[1][0].kind == "no_sources"
