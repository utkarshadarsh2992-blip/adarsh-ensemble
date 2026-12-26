"""Exercise adapter -> selected model -> native tools -> exact Groq helper -> selected final."""
import asyncio
import json

import httpx
import pytest

import chat_adapter
import config
import health
import standard_agent


@pytest.mark.parametrize("alias", ["kimi-k3.1-pro", "gemini-3.8-flash"])
def test_adapter_skill_search_loop_and_clickable_source(monkeypatch, alias):
    health.reset(clear_usage=True)
    for name in ("GROQ_API_KEY", "NVIDIA_API_KEY", "GEMINI_API_KEY"):
        monkeypatch.setenv(name, "mock-key")
    monkeypatch.setattr(config, "DISABLED_LABELS", frozenset())
    monkeypatch.setattr(config, "RESEARCH_ENABLED", True)
    monkeypatch.setattr(config, "REMOTE_QUALITY", {})
    events = []
    model_count = 0
    def handler(req):
        nonlocal model_count
        body = json.loads(req.content)
        events.append(body)
        assert not {"max_tokens", "max_completion_tokens", "max_output_tokens"}.intersection(body)
        if body["model"] == "openai/gpt-oss-120b":
            assert [t["type"] for t in body["tools"]][0] == "browser_search"
            assert "Public query: NASA lunar exploration" in str(body["messages"])
            message = {"content": "Retrieved NASA evidence", "executed_tools": [{"arguments": {"query": "NASA lunar exploration"},
                "search_results": {"results": [{"title": "NASA lunar exploration", "url": "https://www.nasa.gov/moon/",
                "content": "NASA studies the Moon and lunar exploration."}]}}]}
        else:
            assert body["model"] == config.REGISTRY[alias].model
            assert body["stream"] is False
            model_count += 1
            if model_count == 1:
                message = {"content": "", "tool_calls": [{"id": "skill-1", "type": "function", "function": {
                    "name": "read_agent_skill", "arguments": json.dumps({"skill": "knowledgee-script-writer"})}}]}
            elif model_count == 2:
                assert "Knowledgee Script Writer" in str(body["messages"])
                message = {"content": "", "tool_calls": [{"id": "search-1", "type": "function", "function": {
                    "name": "research_web", "arguments": json.dumps({"query": "NASA lunar exploration"})}}]}
            else:
                assert "NASA studies the Moon" in str(body["messages"])
                message = {"content": "Socho, chaand ke raaz! NASA studies lunar exploration [S1]."}
        return httpx.Response(200, json={"choices": [{"message": message, "finish_reason": "stop"}],
                                          "usage": {"total_tokens": 100}})
    monkeypatch.setattr(standard_agent, "_client", lambda: httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    async def forbidden(*args, **kwargs): raise AssertionError("Tavily/general pre-search must not be called")
    monkeypatch.setattr(chat_adapter.sources, "gather", forbidden)
    try:
        out = asyncio.run(chat_adapter.handle({"mode": "standard", "main_model": alias,
            "text": "Write a Hinglish Reel script about lunar exploration", "reply": {"webSearch": True},
            "learn": {"checks": False, "block": False}}))[0]
        assert out["agent"]["skills_read"] == ["knowledgee-script-writer"]
        assert out["agent"]["quality_status"] == "not_run"
        assert out["research"]["backend"] == "Groq GPT-OSS-120B"
        assert out["research"]["status"] == "sources-retrieved"
        assert out["sources"][0]["url"] == "https://www.nasa.gov/moon/"
        assert "https://www.nasa.gov/moon/" in out["text"]
        assert "Tavily" not in str(out["steps"])
        assert [b["model"] for b in events].count("openai/gpt-oss-120b") == 1
        assert [b["model"] for b in events].count(config.REGISTRY[alias].model) == 3
    finally:
        health.reset(clear_usage=True)


def test_retrieval_helper_rejects_memory_or_wikipedia_only_as_browser_evidence(monkeypatch):
    async def no_browser(*args, **kwargs):
        return {"searches": 0, "sources": [{"url": "https://en.wikipedia.org/wiki/Moon", "title": "Moon"}],
            "evidence": [{"url": "https://en.wikipedia.org/wiki/Moon", "title": "Moon", "text": "Moon"}]}
    monkeypatch.setattr(standard_agent, "_groq_helper_enabled", lambda: True)
    monkeypatch.setattr(standard_agent, "_answer_one", no_browser)
    assert asyncio.run(standard_agent._groq_research_helper("Moon", source_pool=None,
        budget=30, require_browser=True)) == []
