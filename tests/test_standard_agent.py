"""Standard mode = Groq only (openai/gpt-oss-120b) with Groq's built-in browser_search and a local
wikipedia_search tool. No network: an httpx.MockTransport plays Groq and Wikipedia and records every request."""
import asyncio
import json
import os
import sys

import httpx
import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
os.environ["USAGE_FILE"] = os.path.join(os.path.dirname(__file__), ".usage-test.json")
import chat_adapter  # noqa: E402
import config  # noqa: E402
import health  # noqa: E402
import pipeline  # noqa: E402
import standard_agent  # noqa: E402

KEYS = [config.slot_env(n, s) for s in (1, 2, 3)
        for n in ("GROQ_API_KEY", "GEMINI_API_KEY", "OPENROUTER_API_KEY", "CLOUDFLARE_API_TOKEN",
                  "CLOUDFLARE_ACCOUNT_ID", "NVIDIA_API_KEY")]
Q = [{"role": "system", "content": "sys"}, {"role": "user", "content": "Chandrayaan-3 kab land hua?"}]


@pytest.fixture(autouse=True)
def clean(monkeypatch):
    for env in KEYS:
        monkeypatch.delenv(env, raising=False)
    health.reset(clear_usage=True)
    monkeypatch.setattr(config, "STANDARD_CHAIN_LABELS", ("gpt-oss-120b",))
    monkeypatch.setattr(config, "STANDARD_OTHER_PROVIDERS", False)
    yield
    health.reset(clear_usage=True)


def fake_net(monkeypatch, groq_replies):
    """groq_replies: list of (status, body) served in order to Groq calls. Returns the request log."""
    log = []
    replies = list(groq_replies)

    def handler(request: httpx.Request):
        host = request.url.host
        body = json.loads(request.content) if request.content else None
        log.append({"host": host, "auth": request.headers.get("authorization", ""), "body": body,
                    "params": dict(request.url.params),
                    "read_timeout": (request.extensions.get("timeout") or {}).get("read")})
        if host == "api.groq.com":
            status, data = replies.pop(0)
            return httpx.Response(status, json=data)
        if host.endswith("wikipedia.org"):
            return httpx.Response(200, json={"query": {"pages": {"1": {
                "index": 1, "title": "Chandrayaan-3", "fullurl": "https://en.wikipedia.org/wiki/Chandrayaan-3",
                "extract": "Chandrayaan-3 is the third Indian lunar mission. Its lander touched down near the lunar "
                           "south pole on 23 August 2023, making India the fourth country to land on the Moon."}}}})
        raise AssertionError(f"Standard mode must not contact {host}")

    monkeypatch.setattr(standard_agent, "_client", lambda: httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    return log


def test_standard_client_uses_shared_model_transport(monkeypatch):
    sentinel = object()
    monkeypatch.setattr(standard_agent, "make_client", lambda: sentinel)
    assert standard_agent._client() is sentinel


def final(text, **msg):
    return 200, {"choices": [{"message": {"content": text, **msg}, "finish_reason": "stop"}],
                 "usage": {"total_tokens": 50}}


def wiki_call(query):
    return 200, {"choices": [{"message": {"content": "", "tool_calls": [{
        "id": "call_1", "type": "function",
        "function": {"name": "wikipedia_search", "arguments": json.dumps({"query": query})}}]},
        "finish_reason": "tool_calls"}], "usage": {"total_tokens": 30}}


def run(coro):
    return asyncio.run(coro)


def groq_answer(messages, **kwargs):
    """Explicit legacy-test pin; production Standard now defaults to Qwen."""
    kwargs.setdefault("model_label", "gpt-oss-120b")
    return standard_agent.answer(messages, **kwargs)


def test_request_uses_only_gpt_oss_120b_with_both_tools(monkeypatch):
    monkeypatch.setenv("GROQ_API_KEY", "gsk_one")
    monkeypatch.setenv("GEMINI_API_KEY", "gem")  # other providers set: still never called
    log = fake_net(monkeypatch, [final("23 August 2023 ko.")])
    out = run(groq_answer(Q))
    assert out["text"] == "23 August 2023 ko." and out["used"] == "gpt-oss-120b"
    [req] = log
    assert req["host"] == "api.groq.com" and req["auth"] == "Bearer gsk_one"
    body = req["body"]
    assert body["model"] == "openai/gpt-oss-120b" and body["reasoning_effort"] == "low"
    types = [t["type"] for t in body["tools"]]
    assert types == ["browser_search", "function"]
    assert body["tools"][1]["function"]["name"] == "wikipedia_search"


def test_controller_model_timeout_applies_to_direct_standard_groq(monkeypatch):
    monkeypatch.setenv("GROQ_API_KEY", "gsk_one")
    monkeypatch.setitem(config.REMOTE_MODEL_TIMEOUTS, "gpt-oss-120b", 17.0)
    log = fake_net(monkeypatch, [final("23 August 2023 ko.")])
    run(groq_answer(Q, tools=False, web=False, budget=40))
    assert log[0]["read_timeout"] == 17.0


def test_standard_hard_model_deadline_uses_next_groq_key(monkeypatch):
    monkeypatch.setenv("GROQ_API_KEY", "gsk_one")
    monkeypatch.setenv("GROQ_API_KEY_2", "gsk_two")
    monkeypatch.setitem(config.REMOTE_MODEL_TIMEOUTS, "gpt-oss-120b", 0.02)

    class DelayedClient:
        def __init__(self):
            self.calls = []

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def post(self, url, json=None, headers=None, timeout=None):
            key = headers["Authorization"].removeprefix("Bearer ")
            self.calls.append((key, timeout))
            if key == "gsk_one":
                await asyncio.sleep(0.08)
            return httpx.Response(200, json=final("key two answered")[1])

    client = DelayedClient()
    monkeypatch.setattr(standard_agent, "_client", lambda: client)
    result = run(groq_answer(Q, tools=False, web=False, budget=5.0))

    assert result["text"] == "key two answered"
    assert [key for key, _timeout in client.calls] == ["gsk_one", "gsk_two"]
    assert all(timeout == 0.02 for _key, timeout in client.calls)


def test_completed_short_requests_settle_their_tpm_reservations(monkeypatch):
    monkeypatch.setenv("GROQ_API_KEY", "gsk_one")
    monkeypatch.setattr(config, "GROQ_RPM", 0)
    monkeypatch.setattr(config, "GROQ_TPM_DEFAULT", 3000)
    monkeypatch.setattr(config, "RL_MAX_WAIT_S", 0.0)
    log = fake_net(monkeypatch, [final("short answer"), final("another short answer")])

    run(groq_answer(Q, tools=False, web=False, max_tokens=1500, budget=5))
    run(groq_answer(Q, tools=False, web=False, max_tokens=1500, budget=5))

    assert len(log) == 2  # without settlement, two 1,500-token reservations exceed the 2,700-token guard
    key = health.quota_key(standard_agent._base_spec())
    assert health._minute(key, __import__("time").time()) == (2, 100)  # actual usage: 50 tokens each


def test_configured_standard_chain_selects_its_groq_model(monkeypatch):
    monkeypatch.setenv("GROQ_API_KEY", "gsk_one")
    monkeypatch.setattr(config, "STANDARD_CHAIN_LABELS", ("gpt-oss-20b",))
    log = fake_net(monkeypatch, [final("configured model answered")])

    out = run(standard_agent.answer(Q, tools=False, web=False))

    assert out["used"] == "gpt-oss-20b"
    assert log[0]["body"]["model"] == config.REGISTRY["gpt-oss-20b"].model
    assert standard_agent._base_spec().model == config.REGISTRY["gpt-oss-20b"].model


def test_wikipedia_tool_round_trip_and_citation_markers_removed(monkeypatch):
    monkeypatch.setenv("GROQ_API_KEY", "gsk_one")
    log = fake_net(monkeypatch, [wiki_call("Chandrayaan-3"), final("Lander 23 August 2023 ko utra\u30101\u2020L1-L3\u3011.")])
    out = run(groq_answer(Q))
    assert out["text"] == "Lander 23 August 2023 ko utra."
    assert out["wiki"] == ["Chandrayaan-3"]
    assert out["sources"][0]["url"] == "https://en.wikipedia.org/wiki/Chandrayaan-3"
    hosts = [r["host"] for r in log]
    assert hosts == ["api.groq.com", "en.wikipedia.org", "api.groq.com"]
    second = log[2]["body"]["messages"]
    assert second[-2]["role"] == "assistant" and second[-2]["tool_calls"][0]["id"] == "call_1"
    assert second[-1]["role"] == "tool" and "south pole" in second[-1]["content"]


def test_browser_search_sources_are_collected(monkeypatch):
    monkeypatch.setenv("GROQ_API_KEY", "gsk_one")
    executed = [{"type": "browser_search", "arguments": "{}", "search_results": {"results": [
        {"title": "ISRO Chandrayaan-3 landing", "url": "https://www.isro.gov.in/x", "content": "Chandrayaan-3 lander landed on the Moon."},
        {"title": "bad", "url": "http://insecure.example/x"}]}}]
    fake_net(monkeypatch, [final("Aaj ka update.", executed_tools=executed)])
    out = run(groq_answer(Q))
    assert out["searches"] == 1
    assert [(s["n"], s["title"], s["url"]) for s in out["sources"]] == [
        (1, "ISRO Chandrayaan-3 landing", "https://www.isro.gov.in/x")]
    assert "isro.gov.in" in standard_agent.sources_block(out["sources"])


def test_news_links_are_researched_once_and_carried_as_evidence(monkeypatch):
    monkeypatch.setenv("GROQ_API_KEY", "gsk_one")
    supplied = [{"provider": "supplied", "label": "Supplied source", "title": "Reuters JERA report",
                 "url": "https://reuters.com/world/jera", "note": "JERA is in talks with Anthropic and Meta to build data centres near power plants in the Tokyo area.",
                 "text": "JERA is in talks with Anthropic and Meta to build data centres near power plants in the Tokyo area."}]
    seen = []

    async def fetch(text, limit=6):
        seen.append((text, limit))
        return supplied

    monkeypatch.setattr(standard_agent.source_research, "fetch_supplied_news_sources", fetch)
    log = fake_net(monkeypatch, [final("JERA talks are reported near Tokyo.")])
    messages = [{"role": "system", "content": "system"},
                {"role": "user", "content": "Fact-check this news. <news>Article URL: https://reuters.com/world/jera</news>"}]

    out = run(groq_answer(messages))

    assert len(seen) == 1 and seen[0][1] == 3
    user_content = log[0]["body"]["messages"][-1]["content"]
    assert "https://reuters.com/world/jera" in user_content and "near power plants in the Tokyo area" in user_content
    assert [(s["n"], s["title"], s["url"]) for s in out["sources"]] == [
        (1, "Reuters JERA report", "https://reuters.com/world/jera")]
    assert out["evidence"] == [{"title": "Reuters JERA report", "url": "https://reuters.com/world/jera",
                                "text": supplied[0]["text"]}]


def test_limit_402_and_server_down_switch_to_next_groq_key(monkeypatch):
    for env, v in (("GROQ_API_KEY", "gsk_one"), ("GROQ_API_KEY_2", "gsk_two"), ("GROQ_API_KEY_3", "gsk_three")):
        monkeypatch.setenv(env, v)
    log = fake_net(monkeypatch, [(429, {"error": {"message": "Rate limit reached. Please try again in 20s"}}),
                                 (402, {"error": {"message": "credits"}}), final("teesri key se jawab")])
    out = run(groq_answer(Q))
    assert out["text"] == "teesri key se jawab" and out["used"] == "gpt-oss-120b#3"
    assert [r["auth"] for r in log] == ["Bearer gsk_one", "Bearer gsk_two", "Bearer gsk_three"]


def test_5xx_switches_key_and_all_failing_raises_without_other_providers(monkeypatch):
    monkeypatch.setenv("GROQ_API_KEY", "gsk_one")
    monkeypatch.setenv("GROQ_API_KEY_2", "gsk_two")
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-or")
    log = fake_net(monkeypatch, [(503, {"error": "down"}), (500, {"error": "down"})])
    with pytest.raises(standard_agent.StandardError) as e:
        run(groq_answer(Q))
    assert "Groq" in str(e.value) and "HTTP 503" in str(e.value)
    assert {r["host"] for r in log} == {"api.groq.com"}


def test_refused_tool_combo_steps_down_on_the_same_key(monkeypatch):
    monkeypatch.setenv("GROQ_API_KEY", "gsk_one")
    log = fake_net(monkeypatch, [(400, {"error": {"message": "tools not supported together"}}), final("ok")])
    out = run(groq_answer(Q))
    assert out["text"] == "ok"
    assert [t["type"] for t in log[0]["body"]["tools"]] == ["browser_search", "function"]
    # Wikipedia is kept first when the combination is refused (user: Wikipedia research must keep working)
    assert [t["type"] for t in log[1]["body"]["tools"]] == ["function"]
    assert log[1]["body"]["tools"][0]["function"]["name"] == "wikipedia_search"
    assert log[0]["auth"] == log[1]["auth"] == "Bearer gsk_one"


def test_web_search_off_keeps_only_wikipedia(monkeypatch):
    monkeypatch.setenv("GROQ_API_KEY", "gsk_one")
    log = fake_net(monkeypatch, [wiki_call("Chandrayaan-3"), final("23 August 2023.")])
    out = run(groq_answer(Q, web=False))
    assert out["text"] == "23 August 2023." and out["wiki"] == ["Chandrayaan-3"]
    groq = [r for r in log if r["host"] == "api.groq.com"]
    for req in groq:
        assert all(t["type"] != "browser_search" for t in req["body"].get("tools", []))
    assert [t["function"]["name"] for t in groq[0]["body"]["tools"]] == ["wikipedia_search"]
    assert "en.wikipedia.org" in [r["host"] for r in log]


def test_web_search_off_refused_wikipedia_never_falls_back_to_browser(monkeypatch):
    monkeypatch.setenv("GROQ_API_KEY", "gsk_one")
    log = fake_net(monkeypatch, [(400, {"error": {"message": "tool refused"}}), final("bina tools")])
    out = run(groq_answer(Q, web=False))
    assert out["text"] == "bina tools"
    assert "tools" not in log[1]["body"]
    assert standard_agent.research_hint(False) != standard_agent.research_hint(True)
    assert "browser_search" not in standard_agent.research_hint(False)


def test_no_groq_key_is_a_clear_error_even_with_other_keys(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "gem")
    fake_net(monkeypatch, [])
    with pytest.raises(standard_agent.StandardError) as e:
        run(groq_answer(Q))
    assert "Groq key" in str(e.value)


def test_tool_rounds_are_bounded(monkeypatch):
    monkeypatch.setenv("GROQ_API_KEY", "gsk_one")
    replies = [wiki_call(f"q{i}") for i in range(standard_agent.MAX_TOOL_ROUNDS)] + [final("bas")]
    log = fake_net(monkeypatch, replies)
    out = run(groq_answer(Q))
    assert out["text"] == "bas"
    groq = [r for r in log if r["host"] == "api.groq.com"]
    assert len(groq) == standard_agent.MAX_TOOL_ROUNDS + 1
    assert "tools" not in groq[-1]["body"]  # after the last allowed round the model must answer


def test_chat_adapter_standard_is_groq_only_and_private_records_disable_search(monkeypatch):
    seen = []

    async def fake_answer(messages, **kw):
        seen.append(kw)
        return {"text": "jawab", "used": "gpt-oss-120b", "searches": 1, "wiki": ["x"],
                "sources": [{"title": "Wikipedia: X", "url": "https://en.wikipedia.org/wiki/X"}], "secs": 1.0}

    async def no_pipeline(*a, **k):
        raise AssertionError("Standard must never run the multi-provider council")

    monkeypatch.setattr(standard_agent, "answer", fake_answer)
    monkeypatch.setattr(pipeline, "run", no_pipeline)
    monkeypatch.setattr(chat_adapter, "QUICK_STANDARD", True)
    out = run(chat_adapter.handle({"text": "Photosynthesis samjhao", "mode": "standard", "meta": {"deep": True},
                                   "attachments": [{"name": "a.txt"}]}))
    assert seen[-1]["tools"] is True and seen[-1]["effort"] == "medium"
    assert "en.wikipedia.org/wiki/X" in out[0]["text"] and "Attachment nahi padha" in out[0]["text"]
    assert any("Wikipedia" in s for s in out[0]["steps"]) and any("Web search" in s for s in out[0]["steps"])
    # voice replies are spoken: no sources block
    out = run(chat_adapter.handle({"text": "Photosynthesis samjhao", "mode": "standard", "meta": {"voice": True}}))
    assert "Sources" not in out[0]["text"]

    monkeypatch.setattr(chat_adapter.app_context, "context",
                        lambda body, text: "\n\n[Permitted relevant app records; private]\n- reminder: doctor 5pm")
    n = len(seen)
    run(chat_adapter.handle({"text": "doctor ke baare mein maine kya likha tha, samjhao", "mode": "standard"}))
    assert len(seen) == n + 1 and seen[-1]["tools"] is False


def test_chat_adapter_passes_the_web_search_setting(monkeypatch):
    seen = []

    async def fake_answer(messages, **kw):
        seen.append((messages, kw))
        return {"text": "jawab", "used": "gpt-oss-120b", "searches": 0, "wiki": ["Moon"],
                "sources": [], "secs": 1.0}

    monkeypatch.setattr(standard_agent, "answer", fake_answer)
    monkeypatch.setattr(chat_adapter, "QUICK_STANDARD", True)
    q = "Chand ki doori kitni hai, samjhao"
    out = run(chat_adapter.handle({"text": q, "mode": "standard", "reply": {"web": "off"}}))
    assert seen[-1][1]["web"] is False and seen[-1][1]["tools"] is True
    assert "browser_search" not in seen[-1][0][0]["content"]
    assert any("web search off" in s for s in out[0]["steps"])
    run(chat_adapter.handle({"text": q, "mode": "standard", "reply": {"web": "on"}}))
    assert seen[-1][1]["web"] is True
    run(chat_adapter.handle({"text": q, "mode": "standard"}))  # older app / background voice config: default on
    assert seen[-1][1]["web"] is True


def test_auto_factcheck_and_quota_warning_follow_the_model_actually_used(monkeypatch):
    monkeypatch.setattr(config, "STANDARD_CHAIN_LABELS", ("gpt-oss-120b",))
    seen_specs, checked = [], []

    async def fake_answer(messages, **kw):
        return {"text": "A fact from 2023.", "used": "gpt-oss-20b#2", "searches": 0,
                "wiki": [], "sources": [], "secs": 1.0}

    def used_frac(spec):
        seen_specs.append(spec)
        return 0.9 if spec.model == config.REGISTRY["gpt-oss-20b"].model else 0.0

    async def fake_check(*args, **kwargs):
        checked.append(True)
        return None

    monkeypatch.setattr(standard_agent, "answer", fake_answer)
    monkeypatch.setattr(health, "used_frac", used_frac)
    monkeypatch.setattr(chat_adapter.truth, "should_check", lambda *args: True)
    monkeypatch.setattr(chat_adapter.truth, "check", fake_check)

    out = run(chat_adapter.handle({"text": "Photosynthesis kya hai?", "mode": "standard",
                                   "truth": {"check": "auto"}, "meta": {"deep": True}}))[0]

    assert not checked  # 20b has only 10% left, so its optional auto check is skipped
    assert seen_specs and all(s.model == config.REGISTRY["gpt-oss-20b"].model and s.key_slot == 2
                              for s in seen_specs)
    assert out["quota"] == {"provider": "groq", "left": 0.1}


def test_standard_answer_strips_citations_without_a_displayed_source(monkeypatch):
    async def fake_gather(_text):
        row = {"provider": "reuters", "label": "Reuters", "title": "Verified report",
               "url": "https://reuters.com/story"}
        return ("\n\n[SOURCES — fetched just now]\n[S1] Reuters · Verified report · https://reuters.com/story", [row])

    async def fake_answer(_messages, **_kw):
        return {"text": "Claim [S1] is supported; invented citation [S2] is not.", "used": "gpt-oss-120b",
                "searches": 0, "wiki": [], "sources": [{"n": 1, "title": "Verified report",
                 "url": "https://reuters.com/story"}], "secs": 1.0}

    monkeypatch.setattr(chat_adapter.sources, "gather", fake_gather)
    monkeypatch.setattr(standard_agent, "answer", fake_answer)
    out = run(chat_adapter.handle({"text": "Alibaba sold shares <news> fact check this claim", "mode": "standard",
                                   "meta": {"deep": True}}))[0]

    assert "Claim [S1] is supported" in out["text"]
    assert "[S2]" not in out["text"]
    assert "[S1] [Verified report](https://reuters.com/story)" in out["text"]
    assert out["text"].count("**Sources consulted**") == 1
def test_owner_allowed_other_provider_answers_with_wikipedia_context(monkeypatch):
    import llm
    import research
    monkeypatch.setattr(config, "STANDARD_OTHER_PROVIDERS", True)
    monkeypatch.setattr(config, "STANDARD_CHAIN_LABELS", ("gemini-3.1-flash-lite",))
    async def wiki(client, q, n, chars):
        return [{"title": "Wikipedia: Gravity", "url": "https://en.wikipedia.org/wiki/Gravity", "text": "Gravity pulls."}]
    seen = {}
    async def chat(client, spec, messages, **kw):
        seen["spec"], seen["messages"] = spec, messages
        return "Gravity sab ko kheenchti hai."
    monkeypatch.setattr(research, "_wikipedia", wiki)
    monkeypatch.setattr(llm, "chat", chat)
    out = run(standard_agent.answer([{"role": "user", "content": "Explain gravity"}], tools=True, web=False))
    assert out["used"] == "gemini-3.1-flash-lite" and out["text"] == "Gravity sab ko kheenchti hai."
    assert seen["spec"].provider == "gemini" and seen["spec"].fallbacks == ()
    assert "[TURN SOURCES" in seen["messages"][-1]["content"]
    assert out["sources"][0]["url"] == "https://en.wikipedia.org/wiki/Gravity"
def test_non_groq_standard_model_is_refused_without_the_owner_flag(monkeypatch):
    monkeypatch.setattr(config, "STANDARD_OTHER_PROVIDERS", False)
    with pytest.raises(standard_agent.StandardError):
        standard_agent._base_spec("gemini-3.1-flash-lite")


@pytest.mark.parametrize("style", ["2.9", "9.2"])
def test_live_answer_researches_on_same_primary_in_both_styles(monkeypatch, style):
    monkeypatch.setenv("GROQ_API_KEY", "gsk_one")
    executed = [{"type": "browser_search", "search_results": {"results": [
        {"title": "ISRO Chandrayaan-3 update", "url": "https://www.isro.gov.in/update",
         "content": "ISRO reports a Chandrayaan-3 mission update."}]}}]
    log = fake_net(monkeypatch, [final("Data updated to 2024. An old remembered answer."),
                                final("ISRO reports a Chandrayaan-3 update.", executed_tools=executed)])
    out = run(chat_adapter.handle({"text": "Latest ISRO Chandrayaan-3 update batao", "mode": "standard",
                                   "reply": {"std": style}}))[0]
    assert len(log) == 2
    assert all(r["body"]["model"] == "openai/gpt-oss-120b" and r["auth"] == "Bearer gsk_one" for r in log)
    assert all(r["body"]["reasoning_effort"] == "medium" for r in log)
    assert "Current calendar date (UTC):" in log[0]["body"]["messages"][0]["content"]
    assert "2024" not in out["text"] and "An old remembered answer" not in out["text"]
    assert out["sources"][0]["url"] == "https://www.isro.gov.in/update"
    assert out["freshness"]["status"] == "sources-retrieved"


def test_live_answer_without_relevant_evidence_is_not_presented_as_current(monkeypatch):
    monkeypatch.setenv("GROQ_API_KEY", "gsk_one")
    unrelated = [{"search_results": {"results": [{"title": "Photosynthesis", "url": "https://example.org/leaf",
                                                 "content": "Plants and green leaves use sunlight."}]}}]
    log = fake_net(monkeypatch, [final("Data updated to 2024. Invented latest spacecraft."),
                                final("An invented latest update.", executed_tools=unrelated)])
    out = run(groq_answer([{"role": "user", "content": "Latest ISRO Chandrayaan update"}]))
    assert len(log) == 2 and "latest jaankari verify nahi kar paaya" in out["text"]
    assert "Invented" not in out["text"] and "2024" not in out["text"] and out["sources"] == []
    assert out["freshness"]["status"] == "unavailable"


def test_live_web_off_never_requests_browser_or_pretends_memory_is_latest(monkeypatch):
    monkeypatch.setenv("GROQ_API_KEY", "gsk_one")
    log = fake_net(monkeypatch, [final("Old remembered spacecraft update.")])
    out = run(groq_answer([{"role": "user", "content": "Latest ISRO Chandrayaan update"}], web=False))
    assert len(log) == 1
    assert all(t["type"] != "browser_search" for t in log[0]["body"].get("tools", []))
    assert "live web research off" in out["text"] and "Old remembered" not in out["text"]


def test_personal_abhi_question_is_not_discarded_as_a_failed_live_search(monkeypatch):
    monkeypatch.setenv("GROQ_API_KEY", "gsk_one")
    log = fake_net(monkeypatch, [final("Sir, aapne doctor ki reminder likhi thi.")])
    out = run(groq_answer([{"role": "user", "content": "Abhi maine kya likha tha?"}], tools=False))
    assert len(log) == 1 and "tools" not in log[0]["body"]
    assert "doctor ki reminder" in out["text"]


def test_adapter_combines_candidates_and_supplied_pages_once_without_rebinding(monkeypatch):
    monkeypatch.setenv("GROQ_API_KEY", "gsk_one")
    candidate = {"title": "Gravity physics overview", "label": "Textbook", "url": "https://example.org/candidate"}
    supplied = {"title": "NASA gravity physics report", "label": "NASA", "url": "https://science.nasa.gov/gravity",
                "text": "NASA gravity physics report explains free fall."}
    async def gather(text):
        return chat_adapter.sources.block([candidate]), [candidate]
    async def fetch(text, limit=3):
        assert text == "Explain gravity physics with NASA"
        return [supplied]
    monkeypatch.setattr(chat_adapter.sources, "gather", gather)
    monkeypatch.setattr(standard_agent.source_research, "fetch_supplied_news_sources", fetch)
    log = fake_net(monkeypatch, [final("The NASA explanation [S2]. Invalid [S3].")])
    out = run(chat_adapter.handle({"text": "Explain gravity physics with NASA", "mode": "standard"}))[0]
    prompt = log[0]["body"]["messages"][-1]["content"]
    assert prompt.count("[TURN SOURCES") == 1 and "[S1]" in prompt and "[S2]" in prompt
    assert out["sources"][0]["n"] == 2 and len(out["sources"]) == 1
    assert "[S2] [NASA gravity physics report](https://science.nasa.gov/gravity)" in out["text"]
    assert "[S1]" not in out["text"] and "[S3]" not in out["text"]
    assert out["text"].count("**Sources consulted**") == 1


def test_source_prompt_is_not_truncated_by_private_context_budget(monkeypatch):
    monkeypatch.setenv("GROQ_API_KEY", "gsk_one")
    candidate = {"title": "Gravity physics textbook", "label": "Textbook", "url": "https://example.org/textbook"}
    async def gather(text):
        return chat_adapter.sources.block([candidate]), [candidate]
    monkeypatch.setattr(chat_adapter.sources, "gather", gather)
    monkeypatch.setattr(chat_adapter.app_context, "philosophy", lambda body: "private background " * 700)
    log = fake_net(monkeypatch, [final("A cited explanation [S1].")])
    out = run(chat_adapter.handle({"text": "Explain gravity physics", "mode": "standard"}))[0]
    prompt = log[0]["body"]["messages"][-1]["content"]
    assert "[S1] Textbook" in prompt and "https://example.org/textbook" in prompt
    assert "[S1]" in out["text"] and len(out["sources"]) == 1


def test_owner_enabled_other_provider_tools_off_never_looks_up_private_context(monkeypatch):
    import llm
    import research
    monkeypatch.setattr(config, "STANDARD_OTHER_PROVIDERS", True)
    monkeypatch.setattr(config, "STANDARD_CHAIN_LABELS", ("gemini-3.1-flash-lite",))
    async def forbidden(*args, **kwargs):
        raise AssertionError("Research is off; private records must not reach Wikipedia or web search")
    async def chat(client, spec, messages, **kw):
        assert spec.fallbacks == ()
        return "Sir, doctor reminder 5pm ki thi."
    monkeypatch.setattr(research, "_wikipedia", forbidden)
    monkeypatch.setattr(research, "_tavily", forbidden)
    monkeypatch.setattr(standard_agent.source_research, "fetch_supplied_news_sources", forbidden)
    monkeypatch.setattr(llm, "chat", chat)
    out = run(standard_agent.answer([{"role": "user", "content": "Abhi doctor reminder?\n\n[Private records] 5pm"}], tools=False))
    assert "5pm" in out["text"] and out["sources"] == []


def test_adapter_research_off_disables_all_standard_search_tools(monkeypatch):
    seen = []
    async def no_gather(text):
        raise AssertionError("Disabled research must not gather candidates")
    async def answer(messages, **kw):
        seen.append(kw)
        return {"text": "A stable answer.", "used": "gpt-oss-120b", "searches": 0, "wiki": [], "sources": [], "secs": 0.1}
    monkeypatch.setattr(chat_adapter.sources, "gather", no_gather)
    monkeypatch.setattr(standard_agent, "answer", answer)
    run(chat_adapter.handle({"text": "Explain gravity physics", "mode": "standard", "reply": {"research": "off"}}))
    assert seen[0]["tools"] is False


def test_owner_enabled_other_provider_current_lookup_uses_only_public_question(monkeypatch):
    import llm
    import research
    monkeypatch.setattr(config, "STANDARD_OTHER_PROVIDERS", True)
    monkeypatch.setattr(config, "STANDARD_CHAIN_LABELS", ("gemini-3.1-flash-lite",))
    seen = []
    async def tavily(client, query, limit, chars):
        seen.append(query)
        assert query == "Latest AI model"
        return [{"title": "New AI model release", "url": "https://example.org/ai-release",
                 "text": "A new AI model release is reported."}]
    async def wiki(*args, **kwargs):
        raise AssertionError("Wikipedia is not a substitute for the required current web lookup")
    async def chat(client, spec, messages, **kw):
        assert spec.fallbacks == () and "[S1]" in messages[-1]["content"]
        return "A new AI model is reported [S1]."
    monkeypatch.setattr(research, "_tavily", tavily)
    monkeypatch.setattr(research, "_wikipedia", wiki)
    monkeypatch.setattr(llm, "chat", chat)
    out = run(standard_agent.answer([{"role": "user", "content": "Latest AI model\n\n[Private history] secret doctor note"}],
                                    question="Latest AI model"))
    assert seen == ["Latest AI model"] and out["searches"] == 1
    assert out["sources"][0]["n"] == 1 and out["freshness"]["status"] == "sources-retrieved"


def test_long_continuation_is_bounded_and_sees_stable_browser_source_ids(monkeypatch):
    monkeypatch.setenv("GROQ_API_KEY", "gsk_one")
    first = "PART_ONE_START " + "x" * 12000
    executed = [{"search_results": {"results": [{"title": "Gravity physics reference", "url": "https://example.org/gravity",
                                                  "content": "Gravity physics explains falling objects."}]}}]
    status, data = final(first, executed_tools=executed)
    data["choices"][0]["finish_reason"] = "length"
    log = fake_net(monkeypatch, [(status, data), final("PART_TWO [S1].")])
    out = run(groq_answer([{"role": "user", "content": "Explain gravity physics"}]))
    assert len(log) == 2 and out["text"].startswith("PART_ONE_START") and "PART_TWO [S1]" in out["text"]
    context = log[1]["body"]["messages"]
    assert len(context[-2]["content"]) == 2500 and "PART_ONE_START" not in context[-2]["content"]
    assert "[S1]" in context[-1]["content"] and "https://example.org/gravity" in context[-1]["content"]
    assert out["sources"][0]["n"] == 1 and not out["incomplete"]


def test_long_answer_guard_returns_existing_parts_not_an_error(monkeypatch):
    monkeypatch.setenv("GROQ_API_KEY", "gsk_one")
    monkeypatch.setattr(config, "GROQ_RPM", 0)
    monkeypatch.setattr(config, "GROQ_TPM_DEFAULT", 1000)
    monkeypatch.setattr(standard_agent, "_est_tokens", lambda msgs: 100 if len(msgs) <= 2 else 10000)
    status, data = final("A useful first answer part.")
    data["choices"][0]["finish_reason"] = "length"
    log = fake_net(monkeypatch, [(status, data)])
    out = run(groq_answer(Q))
    assert len(log) == 1 and out["incomplete"] is True
    assert out["text"].startswith("A useful first answer part.") and "jawab adhura" in out["text"]


def test_partial_note_survives_an_unclosed_hidden_learning_block(monkeypatch):
    async def answer(messages, **kw):
        return {"text": "Useful text.\n<<<ADARSH_CHECK\n{\"questions\": [", "incomplete": True,
                "used": "gpt-oss-120b", "searches": 0, "wiki": [], "sources": [], "secs": 0.1}
    monkeypatch.setattr(standard_agent, "answer", answer)
    out = run(chat_adapter.handle({"text": "Explain gravity physics", "mode": "standard"}))[0]
    assert out["incomplete"] and "jawab adhura" in out["text"] and "<<<ADARSH_CHECK" not in out["text"]


def test_model_cannot_execute_unsolicited_tools_when_research_is_off(monkeypatch):
    monkeypatch.setenv("GROQ_API_KEY", "gsk_one")
    log = fake_net(monkeypatch, [wiki_call("private doctor secret"), final("A private answer.")])
    out = run(groq_answer(Q, tools=False))
    assert out["text"] == "A private answer."
    assert all(r["host"] == "api.groq.com" for r in log) and out["wiki"] == []


def test_temporal_request_to_study_is_not_a_current_fact_query(monkeypatch):
    monkeypatch.setenv("GROQ_API_KEY", "gsk_one")
    log = fake_net(monkeypatch, [final("Inertia is resistance to changes in motion.")])
    out = run(groq_answer([{"role": "user", "content": "Abhi inertia in physics samjhao"}]))
    assert len(log) == 1 and "Inertia" in out["text"] and not out["freshness"]["requested"]
    assert standard_agent.needs_live_research("Abhi kaunsa AI model achha hai")


def test_controller_research_off_blocks_standard_prefetch_and_tools(monkeypatch):
    seen = []

    async def forbidden_gather(_text):
        raise AssertionError("Controller research=false must not prefetch public sources")

    async def fake_answer(_messages, **kw):
        seen.append(kw)
        return {"text": "Stable answer.", "used": "gpt-oss-120b", "searches": 0, "wiki": [],
                "sources": [], "secs": 0.1}

    monkeypatch.setattr(chat_adapter, "QUICK_STANDARD", True)
    monkeypatch.setattr(config, "REMOTE_QUALITY", {"research": False})
    monkeypatch.setattr(chat_adapter.sources, "gather", forbidden_gather)
    monkeypatch.setattr(standard_agent, "answer", fake_answer)
    out = run(chat_adapter.handle({"text": "Explain gravity physics", "mode": "standard",
                                   "reply": {"research": "on"}}))[0]

    assert out["text"] == "Stable answer."
    assert seen and seen[0]["tools"] is False
