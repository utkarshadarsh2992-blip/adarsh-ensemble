"""Turn-local provenance: source identity/relevance is not a fact-check verdict."""
import sources
from standard_sources import TurnSources, footer, strip_unknown_citations


def row(n, **extra):
    return {"title": f"Gravity physics source {n}", "url": f"https://example.org/gravity/{n}",
            "text": "Gravity physics explains free fall and acceleration.", **extra}


def test_two_input_pools_share_one_namespace_and_dedupe_without_rebinding():
    pool = TurnSources("Explain gravity physics")
    pool.add([row(1)], kind="candidate")
    pool.add([row(2)], relevant=False, live=True)
    prompt = pool.block()
    assert "[S1]" in prompt and "[S2]" in prompt
    pool.add([row(2, url="https://example.org/gravity/2#fragment")], visible=True)
    assert len(pool.rows) == 2
    text, shown = pool.finish("Source two supports this claim [S2].")
    assert [s["n"] for s in shown] == [2]  # uncited candidate S1 is not appended; S2 never becomes S1
    assert shown[0]["url"].endswith("/2") and "[S2]" in text
    assert "[S2]" in footer(shown) and "[S1]" not in footer(shown)


def test_unused_candidates_and_search_landing_pages_are_not_answer_sources():
    pool = TurnSources("Explain gravity physics")
    pool.add([row(1), row(2, note="search link (no public API)")], kind="candidate")
    pool.block()
    text, shown = pool.finish("A plain textbook explanation.")
    assert shown == [] and len(pool.rows) == 1 and footer(shown) == ""


def test_sources_omitted_by_prompt_budget_cannot_validate_a_citation():
    pool = TurnSources("Explain gravity physics")
    pool.add([row(i, title="Gravity physics " + "x" * 150, text="x" * 900,
                       url="https://example.org/" + str(i) + "a" * 300) for i in range(12)], kind="candidate")
    pool.block()
    missing = {r["n"] for r in pool.rows} - pool.visible_ids
    assert missing
    hidden = max(missing)
    text, shown = pool.finish(f"An invented source marker [S{hidden}].")
    assert "[S" not in text and shown == []
    assert all(e["url"] != pool.rows[hidden - 1]["url"] for e in pool.evidence())


def test_browser_native_markers_cannot_guess_our_numbered_ids():
    pool = TurnSources("Explain gravity physics")
    pool.add([row(1)], native_read=True, live=True)
    text, shown = pool.finish("A guessed source ID [S1].")
    assert "[S1]" not in text and shown[0]["n"] == 1
    assert pool.has_live_text()  # retrieved, NOT automatically verified or current publication


def test_unshown_fetched_page_is_not_model_evidence_or_live_support():
    pool = TurnSources("Explain gravity physics")
    pool.add([row(1)], relevant=False, live=True)
    assert not pool.has_live_text()
    assert pool.evidence() == []
    assert pool.finish("An answer.")[1] == []
    pool.block()
    assert pool.has_live_text() and len(pool.evidence()) == 1


def test_read_results_are_filtered_and_source_ids_do_not_close_gaps():
    pool = TurnSources("Explain gravity physics")
    pool.add([row(1)], kind="candidate")
    assert pool.add([{"title": "Photosynthesis in green leaves", "url": "https://example.org/leaves",
                      "text": "Plants use sunlight to make sugars."}], native_read=True) == []
    added = pool.add([row(2)], native_read=True)
    assert added[0]["n"] == 2
    text, shown = pool.finish("An answer [S99].")
    assert "[S99]" not in text and [s["n"] for s in shown] == [2]
    assert "[S2]" in footer(shown)
    assert "[S1]" not in strip_unknown_citations("bad [S1], valid [S2]", shown)


def test_cross_domain_inertia_is_rejected_without_banning_precise_topic_queries():
    bad = {"title": "Inertia in financial markets: a behavioral study",
           "text": "Investor behavior and stock returns", "url": "https://example.org/finance"}
    assert not sources.is_relevant_source("What is inertia in physics and how does it affect a moving body?", bad)
    assert sources.is_relevant_source("Explain inertia", {"title": "Inertia", "text": "Physics of inertia"})


def test_unsafe_urls_and_markdown_titles_cannot_forge_footer_links():
    pool = TurnSources("Explain gravity physics")
    assert pool.add([row(1, url="https://user:pass@example.org/x"), row(2, url="javascript:alert(1)")]) == []
    pool.add([row(3, title="Gravity [physics]\\\nnew", url="https://example.org/a(b)")], visible=True)
    _, shown = pool.finish("Gravity physics [S1].")
    rendered = footer(shown)
    assert "Gravity physicsnew" in rendered and "a%28b%29" in rendered


def test_ai_acronyms_and_hinglish_filler_do_not_hide_relevant_current_model_sources():
    result = {"title": "A new AI model release", "text": "A new AI model is available.",
              "url": "https://example.org/ai"}
    for question in ("Latest AI models", "Abhi kaunsa AI model achha hai", "Which AI model is best currently?"):
        pool = TurnSources(question)
        assert pool.add([result], live=True, native_read=True), question
        assert pool.has_live_text()


def test_current_price_question_matches_pricing_and_prices_without_cross_domain_leakage():
    for title in ("ChatGPT pricing", "ChatGPT prices", "ChatGPT price"):
        result = {"title": title, "text": "ChatGPT subscription pricing details.", "url": "https://example.org/pricing"}
        pool = TurnSources("latest ChatGPT price batao")
        assert pool.add([result], live=True, native_read=True), title
        assert pool.has_live_text()


def test_translated_tool_query_can_match_a_non_latin_question_without_rebinding_ids():
    pool = TurnSources("जड़त्व क्या है समझाओ")
    rows = [{"title": "Inertia physics", "url": "https://example.org/inertia",
             "text": "Inertia in physics is resistance to motion changes."}]
    assert pool.add(rows, query="inertia physics", native_read=True)
    assert pool.finish("An explanation.")[1][0]["n"] == 1


def test_live_read_evidence_is_not_crowded_out_by_earlier_candidates():
    pool = TurnSources("Explain gravity physics")
    pool.add([row(i) for i in range(6)], kind="candidate")
    pool.block()
    pool.add([row(9)], native_read=True, live=True)
    assert pool.evidence()[0]["url"].endswith("/9")


def test_candidate_capacity_is_reserved_and_new_browser_ids_win_continuation_space():
    pool = TurnSources("Explain gravity physics")
    pool.add([row(i, text="Gravity physics " * 70) for i in range(6)], kind="candidate")
    pool.add([row(i, text="Gravity physics " * 70) for i in range(6, 9)], live=True)
    pool.block()
    browser = pool.add([row(i) for i in range(9, 14)], live=True, native_read=True)
    assert [r["n"] for r in browser] == [10, 11, 12, 13, 14]
    block = pool.block()
    assert all(f"[S{r['n']}]" in block for r in browser)
    assert block.index("[S14]") < block.index("[S10]")
    assert pool.rows[0]["n"] == 1 and pool.rows[0]["kind"] == "candidate"
    # A direct caller cannot consume the entire bounded pool with public candidates either.
    other = TurnSources("Explain gravity physics")
    assert len(other.add([row(i) for i in range(18)], kind="candidate")) == 6
    assert len(other.add([row(99)], native_read=True, live=True)) == 1
