"""Mocked contract tests for the app-owned Qwen Standard research loop."""
import asyncio
import json
import os
import sys

import httpx
import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
os.environ["USAGE_FILE"] = "/tmp/usage-qwen-research-test.json"

import config  # noqa: E402
import health  # noqa: E402
import standard_agent  # noqa: E402


QWEN_ALIASES = ("own-qwen27", "own-qwen35")
QUESTION = [{"role": "user", "content": "Explain gravity physics"}]


def run(coro):
    return asyncio.run(coro)


def final(text, *, finish="stop"):
    return 200, {"choices": [{"message": {"content": text}, "finish_reason": finish}],
                 "usage": {"total_tokens": 24}}


def tool_call(query="latest public fact"):
    return 200, {"choices": [{"message": {"content": "", "tool_calls": [{
        "id": "qwen-call-1", "type": "function",
        "function": {"name": "research_web", "arguments": json.dumps({"query": query}),
        }}]}, "finish_reason": "tool_calls"}], "usage": {"total_tokens": 24}}


def tool_calls(calls):
    return 200, {"choices": [{"message": {"content": "", "tool_calls": calls},
                                "finish_reason": "tool_calls"}], "usage": {"total_tokens": 24}}


@pytest.fixture(autouse=True)
def clean(monkeypatch):
    for env in ("ADARSH_QWEN27_API_KEY", "ADARSH_QWEN35_API_KEY", "GROQ_API_KEY"):
        monkeypatch.delenv(env, raising=False)
    monkeypatch.setattr(config, "STANDARD_CHAIN_LABELS", ("own-qwen27",))
    monkeypatch.setattr(config, "DISABLED_LABELS", frozenset())
    monkeypatch.setattr(config, "DISABLED_PROVIDERS", frozenset(), raising=False)
    health.reset(clear_usage=True)
    yield
    health.reset(clear_usage=True)


def fake_qwen_client(monkeypatch, replies, seen=None):
    replies = list(replies)
    seen = seen if seen is not None else []

    def handler(request: httpx.Request):
        body = json.loads(request.content) if request.content else {}
        seen.append({"url": str(request.url), "auth": request.headers.get("authorization", ""), "body": body})
        status, data = replies.pop(0)
        return httpx.Response(status, json=data)

    monkeypatch.setattr(standard_agent, "_client",
                        lambda: httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    return seen


def test_both_owner_qwen_aliases_are_strict_and_stable_without_forced_groq(monkeypatch):
    for alias in QWEN_ALIASES:
        seen = []
        monkeypatch.setattr(config, "STANDARD_CHAIN_LABELS", (alias,))
        fake_qwen_client(monkeypatch, [final("Gravity attracts masses.")], seen)
        async def no_helper(*args, **kwargs):
            raise AssertionError("stable Qwen answer must not force the Groq helper")
        monkeypatch.setattr(standard_agent, "_groq_research_helper", no_helper)
        out = run(standard_agent.answer(QUESTION, tools=True, web=True))
        assert out["used"] == alias and out["text"] == "Gravity attracts masses."
        assert len(seen) == 1 and seen[0]["url"].endswith("/v1/chat/completions")
        assert seen[0]["body"]["model"] == config.REGISTRY[alias].model
        assert seen[0]["body"]["stream"] is False
        assert seen[0]["body"]["tools"][0]["function"]["name"] == "research_web"
        assert not seen[0]["auth"]  # optional self-hosted auth must not be fabricated
        assert seen[0]["body"]["messages"][-1]["content"] == "Explain gravity physics"


def test_model_initiated_search_delivers_source_block_and_clickable_citation(monkeypatch):
    seen = []
    fake_qwen_client(monkeypatch, [tool_call("public gravity source"), final("Gravity pulls objects [S1].")], seen)
    async def local_search(client, query, *, live):
        assert query == "public gravity source" and live is False
        return [{"title": "Gravity reference", "url": "https://example.org/gravity",
                 "text": "Gravity is an attraction between masses."}]
    monkeypatch.setattr(standard_agent, "_qwen_public_search", local_search)
    out = run(standard_agent.answer(QUESTION, tools=True, web=True))
    assert len(seen) == 2
    assert "tools" in seen[0]["body"]
    tool_messages = [m for m in seen[1]["body"]["messages"] if m.get("role") == "tool"]
    assert tool_messages and "[S1]" in tool_messages[0]["content"]
    assert out["text"] == "Gravity pulls objects [S1]."
    assert out["sources"][0]["url"] == "https://example.org/gravity"


def test_live_qwen_gets_groq_evidence_but_not_groq_prose(monkeypatch):
    question = [{"role": "user", "content": "What is the latest AI model release?"}]
    seen = []
    fake_qwen_client(monkeypatch, [final("A remembered answer."), final("The current release is documented [S1].")], seen)
    helper_queries, helper_budgets = [], []
    async def helper(query, *, source_pool, budget):
        helper_queries.append(query)
        helper_budgets.append(budget)
        return [{"title": "Release report", "url": "https://example.org/release",
                 "text": "The current release was announced this week."}]
    monkeypatch.setattr(standard_agent, "_groq_research_helper", helper)
    out = run(standard_agent.answer(question, tools=True, web=True))
    assert helper_queries == ["What is the latest AI model release?"]
    assert 0.1 < helper_budgets[0] <= standard_agent.QWEN_HELPER_MAX_S
    assert helper_budgets[0] < config.mode_timeout("standard")
    assert len(seen) == 2 and "current release" in seen[1]["body"]["messages"][-1]["content"]
    assert "remembered answer" not in out["text"]
    assert "Release report" not in out["text"]  # app renders metadata separately
    assert out["sources"][0]["url"] == "https://example.org/release"


def test_search_off_does_not_offer_function_tool_or_call_helper(monkeypatch):
    seen = []
    fake_qwen_client(monkeypatch, [final("No live lookup was requested.")], seen)
    async def forbidden(*args, **kwargs):
        raise AssertionError("web-off must not call the Groq helper")
    monkeypatch.setattr(standard_agent, "_groq_research_helper", forbidden)
    out = run(standard_agent.answer([{"role": "user", "content": "Latest AI model release?"}],
                                    tools=True, web=False))
    assert "tools" not in seen[0]["body"]
    assert out["freshness"]["status"] == "unavailable"


def test_research_disabled_does_not_offer_function_tool_or_call_helper(monkeypatch):
    seen = []
    fake_qwen_client(monkeypatch, [final("Research is disabled.")], seen)
    monkeypatch.setattr(config, "RESEARCH_ENABLED", False)

    async def forbidden(*args, **kwargs):
        raise AssertionError("research-off must not call the Groq helper")

    monkeypatch.setattr(standard_agent, "_groq_research_helper", forbidden)
    run(standard_agent.answer([{"role": "user", "content": "Latest AI model release?"}],
                              tools=True, web=True))
    assert "tools" not in seen[0]["body"]


def test_qwen_quota_failure_is_strict_and_does_not_fallback(monkeypatch):
    seen = []
    fake_qwen_client(monkeypatch, [(429, {"error": {"message": "quota exhausted"}})], seen)
    with pytest.raises(standard_agent.StandardError, match="strict Qwen path"):
        run(standard_agent.answer(QUESTION, tools=False, web=False))
    assert len(seen) == 1 and "groq.com" not in seen[0]["url"]


def test_disabled_groq_helper_yields_unavailable_current_answer_without_fabrication(monkeypatch):
    question = [{"role": "user", "content": "Latest AI model release?"}]
    seen = []
    fake_qwen_client(monkeypatch, [final("Old remembered release.")], seen)
    monkeypatch.setattr(config, "DISABLED_LABELS", frozenset({"gpt-oss-120b"}))
    async def forbidden(*args, **kwargs):
        raise AssertionError("disabled Groq helper must not be called")
    monkeypatch.setattr(standard_agent, "_groq_research_helper", forbidden)
    out = run(standard_agent.answer(question, tools=True, web=True))
    assert "verify nahi kar paaya" in out["text"].lower()
    assert "Old remembered" not in out["text"] and out["sources"] == []


def test_tool_round_bound_is_three(monkeypatch):
    seen = []
    fake_qwen_client(monkeypatch, [tool_call("q1"), tool_call("q2"), tool_call("q3"), final("bounded")], seen)
    async def local_search(client, query, *, live):
        return [{"title": query, "url": f"https://example.org/{query}", "text": "Public evidence."}]
    monkeypatch.setattr(standard_agent, "_qwen_public_search", local_search)
    out = run(standard_agent.answer(QUESTION, tools=True, web=True))
    assert out["text"] == "bounded" and len(seen) == standard_agent.QWEN_TOOL_ROUNDS + 1
    assert "tools" not in seen[-1]["body"]


def test_direct_qwen_request_has_tunnel_header_and_no_redirects(monkeypatch):
    seen = {}

    class Client:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_):
            return False

        async def post(self, url, **kwargs):
            seen.update(url=url, **kwargs)
            return httpx.Response(200, json=final("wire contract")[1])

    monkeypatch.setattr(standard_agent, "_client", lambda: Client())
    out = run(standard_agent.answer(QUESTION, tools=False, web=False))
    assert out["text"] == "wire contract"
    assert seen["headers"]["Bypass-Tunnel-Reminder"] == "1"
    assert seen["json"]["stream"] is False
    assert seen["follow_redirects"] is False


def test_public_query_rejects_unsafe_fallback_and_strips_history_before_normalizing():
    assert standard_agent._safe_public_query(
        "private history: API key", "safe public question\n\n[TURN SOURCES — secret history]"
    ) == "safe public question"
    assert standard_agent._safe_public_query("api_key=sk-secret", "safe public question") == "safe public question"
    assert standard_agent._safe_public_query("api_key=sk-secret", "source code: import os") == ""
    assert standard_agent._safe_public_query("safe\n\n[Earlier in this chat] private history", "fallback") == "safe"


def test_unknown_malformed_and_excess_tool_calls_get_paired_error_replies(monkeypatch):
    calls = [
        {"id": "ok", "type": "function", "function": {"name": "research_web",
                                                        "arguments": json.dumps({"query": "gravity"})}},
        {"id": "unknown", "type": "function", "function": {"name": "other_tool", "arguments": "{}"}},
        {"id": "bad", "type": "function", "function": {"name": "research_web", "arguments": "[]"}},
        {"id": "excess", "type": "function", "function": {"name": "research_web",
                                                               "arguments": json.dumps({"query": "fourth"})}},
    ]
    seen = []
    fake_qwen_client(monkeypatch, [tool_calls(calls), final("paired")], seen)

    async def local_search(client, query, *, live):
        return [{"title": query, "url": f"https://example.org/{query}", "text": "Public evidence."}]

    monkeypatch.setattr(standard_agent, "_qwen_public_search", local_search)
    out = run(standard_agent.answer(QUESTION, tools=True, web=True))
    replies = [m for m in seen[1]["body"]["messages"] if m.get("role") == "tool"]
    assert out["text"] == "paired"
    assert [m["tool_call_id"] for m in replies] == ["ok", "unknown", "bad", "excess"]
    assert "unsupported tool" in replies[1]["content"]
    assert "JSON object" in replies[2]["content"]
    assert "per-round" in replies[3]["content"]


def test_stable_qwen_search_tries_tavily_before_wikipedia(monkeypatch):
    calls = []

    async def tavily(client, query, limit, chars):
        calls.append("tavily")
        return [{"title": "Public web", "url": "https://example.org/web", "text": "Web evidence.", "via": "web"}]

    async def wikipedia(client, query, limit, chars):
        calls.append("wikipedia")
        return [{"title": "Wikipedia", "url": "https://en.wikipedia.org/wiki/Gravity",
                 "text": "Wiki evidence.", "via": "wikipedia"}]

    monkeypatch.setattr(standard_agent.research, "_tavily", tavily)
    monkeypatch.setattr(standard_agent.research, "_wikipedia", wikipedia)
    found = run(standard_agent._qwen_public_search(object(), "gravity", live=False))
    assert calls == ["tavily"] and found[0]["via"] == "web"


def test_natural_public_queries_are_not_mistaken_for_code():
    for query in ("Latest update from NASA", "Python release news", "JavaScript language history"):
        assert standard_agent._safe_public_query(query, "") == query
    for query in ("from settings import secrets", "def get_key():", "password: hidden", "select secret from users"):
        assert standard_agent._safe_public_query(query, "") == ""


def test_rewritten_groq_label_is_not_an_eligible_live_helper(monkeypatch):
    from dataclasses import replace
    original = config.REGISTRY["gpt-oss-120b"]
    assert standard_agent._groq_helper_enabled()
    for foreign in (replace(original, provider="nvidia"), replace(original, model="wrong-model")):
        monkeypatch.setitem(config.REGISTRY, "gpt-oss-120b", foreign)
        assert not standard_agent._groq_helper_enabled()


def test_qwen_current_query_with_research_disabled_never_claims_latest(monkeypatch):
    seen = []
    fake_qwen_client(monkeypatch, [final("Unsupported current claim")], seen)
    async def deny(*args, **kwargs):
        pytest.fail("research disabled: no external tool call or supplied-link prefetch")
    monkeypatch.setattr(standard_agent.source_research, "fetch_supplied_news_sources", deny)
    monkeypatch.setattr(standard_agent, "_groq_research_helper", deny)
    result = run(standard_agent.answer([{"role": "user", "content": "Latest news today?"}], tools=False, web=True))
    assert result["freshness"]["status"] == "unavailable"
    assert "Unsupported current claim" not in result["text"]
    assert "tools" not in seen[0]["body"]
