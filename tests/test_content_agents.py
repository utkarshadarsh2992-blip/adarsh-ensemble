"""No live providers: content-agent native tool, evidence, and safety contracts."""
import asyncio
import json
import sys
from types import SimpleNamespace

import httpx
import pytest

import config
import content_agent
import health
import llm
import standard_agent as std
from standard_sources import TurnSources

Q = "Write a Hinglish Reel script about lunar exploration"
FOUND = [{"title": "NASA lunar exploration", "url": "https://www.nasa.gov/moon/", "text": "NASA studies the Moon."}]
READ_TOOL = {"type": "function", "function": {"name": "read_agent_skill", "parameters": {"type": "object"}}}


@pytest.fixture(autouse=True)
def clean(monkeypatch):
    health.reset(clear_usage=True)
    for name in ("GROQ_API_KEY", "NVIDIA_API_KEY", "GEMINI_API_KEY"):
        monkeypatch.setenv(name, "unit-test-key")
    monkeypatch.setattr(config, "DISABLED_LABELS", frozenset())
    monkeypatch.setattr(config, "DISABLED_PROVIDERS", frozenset(), raising=False)
    monkeypatch.setattr(config, "RESEARCH_ENABLED", True)
    fake_skills = SimpleNamespace(READ_SKILL_TOOL=READ_TOOL,
        context_for=lambda alias, question: "Read relevant Knowledgee skill; KQE not yet executed.",
        read_skill=lambda skill, path="SKILL.md": {"skill": skill, "path": path, "text": "User workflow instructions."})
    monkeypatch.setitem(sys.modules, "agent_skills", fake_skills)
    monkeypatch.setattr(std, "_client", lambda: httpx.AsyncClient(transport=httpx.MockTransport(
        lambda req: (_ for _ in ()).throw(AssertionError("unexpected live request")))))
    yield
    health.reset(clear_usage=True)


def call(name, arguments, ident="call-1"):
    return {"id": ident, "type": "function", "function": {"name": name, "arguments": json.dumps(arguments)}}


def run(alias="kimi-k3.1-pro", question=Q, **kwargs):
    return asyncio.run(content_agent.answer(config.REGISTRY[alias], [
        {"role": "system", "content": "Answer."}, {"role": "user", "content": question}],
        tools=kwargs.get("tools", True), web=kwargs.get("web", True), temperature=0.4,
        budget=120, source_pool=TurnSources(question), public_question=question))


@pytest.mark.parametrize("alias", sorted(content_agent.SUPPORTED_MODELS))
def test_both_models_read_skills_search_and_remain_final_writer(monkeypatch, alias):
    model_calls, helper_calls = [], []
    answers = [
        {"text": "", "tool_calls": [call("read_agent_skill", {"skill": "knowledgee-script-writer"})]},
        {"text": "", "tool_calls": [call("research_web", {"query": "NASA lunar exploration"})]},
        {"text": "Hinglish script with NASA research [S1].", "tool_calls": []},
    ]
    async def model(client, spec, messages, **kw):
        model_calls.append((spec, messages.copy(), kw))
        return answers.pop(0)
    async def helper(query, **kw):
        helper_calls.append((query, kw))
        return FOUND
    monkeypatch.setattr(llm, "chat_single", model)
    monkeypatch.setattr(std, "_groq_research_helper", helper)
    out = run(alias)
    assert all(s.label == alias and not s.fallbacks for s, _, _ in model_calls)
    assert helper_calls[0][0] == "NASA lunar exploration"
    assert helper_calls[0][1]["require_browser"] is True
    assert out["used"] == alias and out["searches"] == 1
    assert out["sources"][0]["url"] == FOUND[0]["url"]
    assert out["agent"]["skills_read"] == ["knowledgee-script-writer"]
    assert out["agent"]["quality_status"] == "not_run"
    assert out["agent"]["account_connected"] is False
    assert out["search_backend"] == "Groq GPT-OSS-120B"
    assert "source_block" in model_calls[-1][1][-1]["content"]
    assert all(kw["max_tokens"] is None for _, _, kw in model_calls)


@pytest.mark.parametrize("alias", sorted(content_agent.SUPPORTED_MODELS))
def test_current_question_prefetches_only_gpt_helper(monkeypatch, alias):
    helpers = []
    async def helper(query, **kw):
        helpers.append(query)
        return FOUND
    async def model(client, spec, messages, **kw):
        assert "NASA studies the Moon" in str(messages)
        return {"text": "Today's source-supported update [S1]."}
    monkeypatch.setattr(std, "_groq_research_helper", helper)
    monkeypatch.setattr(llm, "chat_single", model)
    out = run(alias, "Latest NASA lunar exploration news today")
    assert len(helpers) == 1 and out["freshness"]["status"] == "sources-retrieved"


def test_disabled_gpt_does_not_call_any_replacement(monkeypatch):
    monkeypatch.setattr(config, "DISABLED_LABELS", frozenset({"gpt-oss-120b"}))
    async def helper(*args, **kw):
        raise AssertionError("disabled helper called")
    async def model(*args, **kw):
        return {"text": "Invented current news."}
    monkeypatch.setattr(std, "_groq_research_helper", helper)
    monkeypatch.setattr(llm, "chat_single", model)
    out = run(question="Latest NASA news today")
    assert out["research_attempts"] == 0 and out["search_status"] == "unavailable"
    assert "Invented" not in out["text"] and out["sources"] == []


@pytest.mark.parametrize("query", ["api_key=private-test-key", "bearer confidential-token", "/home/ubuntu/private.txt", "def secret(): return key"])
def test_secret_queries_never_reach_helper(monkeypatch, query):
    replies = [{"text": "", "tool_calls": [call("research_web", {"query": query})]}, {"text": "Draft only."}]
    async def model(*args, **kw): return replies.pop(0)
    async def helper(*args, **kw): raise AssertionError("private query crossed provider boundary")
    monkeypatch.setattr(llm, "chat_single", model)
    monkeypatch.setattr(std, "_groq_research_helper", helper)
    assert run()["research_attempts"] == 0


def test_web_off_still_allows_reading_local_skills(monkeypatch):
    seen = []
    replies = [{"text": "", "tool_calls": [call("read_agent_skill", {"skill": "knowledgee-kqe"})]}, {"text": "Draft with checks pending."}]
    async def model(client, spec, messages, **kw):
        seen.append(kw)
        return replies.pop(0)
    monkeypatch.setattr(llm, "chat_single", model)
    out = run(web=False)
    assert out["agent"]["skills_read"] == ["knowledgee-kqe"]
    for kw in seen:
        offered = {t["function"]["name"] for t in kw["tools"]}
        assert {"read_agent_skill", "run_quality_check", "social_account_status"} <= offered
        assert "research_web" not in offered
    assert out["search_status"] == "off"


def test_unsupported_account_tool_returns_error_without_action(monkeypatch):
    seen = []
    replies = [{"text": "", "tool_calls": [call("publish_instagram", {"caption": "bad"})]}, {"text": "Private draft."}]
    async def model(client, spec, messages, **kw):
        seen.append(messages.copy())
        return replies.pop(0)
    monkeypatch.setattr(llm, "chat_single", model)
    out = run()
    assert "Unsupported tool" in seen[1][-1]["content"]
    assert out["agent"]["publishing_available"] is False


def test_native_calls_are_bounded_and_duplicate_ids_repaired():
    raw = [call("research_web", {"query": "NASA"}, "same")] * 100
    normalized = content_agent._calls(raw, 1)
    assert len(normalized) == 12
    assert len({c["id"] for c in normalized}) == 12


def test_selected_model_failure_never_falls_back(monkeypatch):
    selected = []
    async def model(client, spec, *args, **kwargs):
        selected.append(spec.label)
        raise llm.LLMError("HTTP 429")
    monkeypatch.setattr(llm, "chat_single", model)
    with pytest.raises(std.StandardError, match="429"):
        run()
    assert selected == ["kimi-k3.1-pro"]


def test_private_context_disables_external_research(monkeypatch):
    seen = []
    async def model(client, spec, messages, **kw):
        seen.extend(t["function"]["name"] for t in kw["tools"])
        return {"text": "Private planning draft."}
    monkeypatch.setattr(llm, "chat_single", model)
    # Gemini is an approved private-context provider. Hidden context must never enter a helper search.
    spec = config.REGISTRY["gemini-3.8-flash"]
    out = asyncio.run(content_agent.answer(spec, [{"role": "system", "content": "Answer"},
        {"role": "user", "content": Q + "\n<ADARSH_PRIVATE_CONTEXT>private record</ADARSH_PRIVATE_CONTEXT>"}],
        tools=True, web=True, temperature=.4, budget=120, source_pool=TurnSources(Q), public_question=Q))
    assert "research_web" not in seen and out["research_attempts"] == 0


@pytest.mark.parametrize("restriction", ["web-off", "tools-off", "research-disabled", "private-context"])
def test_external_review_cannot_bypass_turn_research_restrictions(monkeypatch, restriction):
    import agent_runtime
    seen = []
    replies = [{"text": "", "tool_calls": [call("run_independent_review", {
        "channel_slug": "channel", "project_slug": "project"})]}, {"text": "Review is pending."}]

    async def model(client, spec, messages, **kw):
        seen.append((messages.copy(), kw))
        return replies.pop(0)

    async def forbidden(*args, **kwargs):
        raise AssertionError("External reviewer crossed a disabled research boundary")

    monkeypatch.setattr(llm, "chat_single", model)
    monkeypatch.setattr(agent_runtime, "execute_tool", forbidden)
    monkeypatch.setattr(std, "_groq_research_helper", forbidden)
    monkeypatch.setattr(config, "RESEARCH_ENABLED", restriction != "research-disabled")
    question = Q + ("\n<ADARSH_PRIVATE_CONTEXT>private record</ADARSH_PRIVATE_CONTEXT>"
                    if restriction == "private-context" else "")
    out = run("gemini-3.8-flash", question, web=restriction != "web-off", tools=restriction != "tools-off")
    offered = {t["function"]["name"] for t in seen[0][1]["tools"]}
    assert "run_quality_check" in offered
    assert "run_independent_review" not in offered
    assert "research_web" not in offered
    reply = json.loads(seen[1][0][-1]["content"])
    assert reply["status"] == "PENDING_REVIEW"
    assert out["agent"]["quality_status"] == "PENDING_REVIEW"
    assert out["research_attempts"] == 0
