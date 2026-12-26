"""Offline contract tests for llm.chat_single's OpenAI tool-call mode."""
import asyncio
import json
import os
import sys

import httpx
import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))

import config  # noqa: E402
import health  # noqa: E402
import llm  # noqa: E402


TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "lookup",
            "description": "Look up one item.",
            "parameters": {
                "type": "object",
                "properties": {"query": {"type": "string"}},
                "required": ["query"],
                "additionalProperties": False,
            },
        },
    }
]


@pytest.fixture(autouse=True)
def configured_groq(monkeypatch):
    for slot in (1, 2, 3):
        monkeypatch.setenv(config.slot_env("GROQ_API_KEY", slot), f"test-groq-key-{slot}")
    health.reset(clear_usage=True)
    yield
    health.reset(clear_usage=True)


def _install_model(monkeypatch, *, extra=None):
    alias = "llm-single-tools-test"
    model = "test/tool-model"
    monkeypatch.setitem(
        config.REGISTRY,
        alias,
        config.ModelSpec(alias, "groq", model, extra=dict(extra or {})),
    )
    return config.ModelSpec(alias, "groq", model)


class MockClient:
    def __init__(self, *responses):
        self.responses = list(responses)
        self.calls = []

    async def post(self, url, *, json, headers, timeout):
        self.calls.append({"url": url, "body": json, "headers": headers, "timeout": timeout})
        return self.responses.pop(0)


def _response(message, *, finish="stop", total_tokens=17):
    return httpx.Response(
        200,
        json={
            "choices": [{"message": message, "finish_reason": finish}],
            "usage": {"total_tokens": total_tokens},
        },
    )


def _run(coro):
    return asyncio.run(coro)


def test_tool_only_reply_is_successful_raw_structured_result_and_accounted(monkeypatch):
    spec = _install_model(monkeypatch, extra={"max_tokens": 999, "reasoning_effort": "high"})
    tool_call = {
        "id": "call_1",
        "type": "function",
        "function": {"name": "lookup", "arguments": '{"query":"Ada"}'},
    }
    client = MockClient(_response({"role": "assistant", "content": None, "tool_calls": [tool_call]},
                                  finish="tool_calls"))

    result = _run(llm.chat_single(
        client,
        spec,
        [{"role": "user", "content": "Find Ada."}],
        temperature=None,
        max_tokens=2048,
        retries=0,
        tools=TOOLS,
    ))

    assert result == {
        "text": "",
        "tool_calls": [tool_call],
        "finish_reason": "tool_calls",
    }
    assert len(client.calls) == 1
    call = client.calls[0]
    assert call["url"].endswith("/chat/completions")
    assert call["body"]["tools"] is TOOLS
    assert call["body"]["stream"] is False
    assert not {"max_tokens", "max_completion_tokens", "max_output_tokens"} & call["body"].keys()
    assert call["body"]["reasoning_effort"] == "high"  # exact registry extras remain intact.
    snapshot = health.snapshot()
    assert snapshot["requests_today"]["groq:test/tool-model"] == 1
    assert snapshot["tokens_today"]["groq:test/tool-model"] == 17


def test_tool_enabled_final_reply_stays_structured_and_does_not_expose_reasoning(monkeypatch):
    spec = _install_model(monkeypatch)
    client = MockClient(_response({
        "role": "assistant",
        "content": "The lookup is complete.",
        "reasoning_content": "private chain of thought",
    }))

    result = _run(llm.chat_single(
        client,
        spec,
        [{"role": "user", "content": "Do the lookup."}],
        temperature=None,
        retries=0,
        tools=TOOLS,
    ))

    assert result == {
        "text": "The lookup is complete.",
        "tool_calls": [],
        "finish_reason": "stop",
    }
    assert "reasoning" not in result
    assert client.calls[0]["body"]["stream"] is False


def test_tool_descriptors_survive_generic_400_recovery_and_caps_stay_omitted(monkeypatch):
    spec = _install_model(monkeypatch, extra={
        "reasoning_effort": "high",
        "max_tokens": 999,
        "max_completion_tokens": 888,
        "max_output_tokens": 777,
    })
    client = MockClient(
        httpx.Response(400, json={"error": {"message": "unsupported reasoning_effort"}}),
        _response({"role": "assistant", "content": "recovered"}),
    )

    result = _run(llm.chat_single(
        client,
        spec,
        [{"role": "system", "content": "be concise"}, {"role": "user", "content": "q"}],
        temperature=None,
        max_tokens=2048,
        retries=0,
        tools=TOOLS,
    ))

    assert result == {"text": "recovered", "tool_calls": [], "finish_reason": "stop"}
    assert len(client.calls) == 2
    first, recovered = (call["body"] for call in client.calls)
    assert first["tools"] is TOOLS and recovered["tools"] is TOOLS
    assert first["stream"] is False and recovered["stream"] is False
    assert first["reasoning_effort"] == "high"
    assert "reasoning_effort" not in recovered
    for body in (first, recovered):
        assert not {"max_tokens", "max_completion_tokens", "max_output_tokens"} & body.keys()


def test_chat_single_tool_mode_rejects_missing_or_disabled_selected_model_without_http(monkeypatch):
    spec = _install_model(monkeypatch)
    client = MockClient(_response({"content": "should not be called"}))

    with pytest.raises(llm.LLMError, match="selected model changed"):
        _run(llm.chat_single(
            client,
            config.ModelSpec(spec.label, spec.provider, "different-model"),
            [{"role": "user", "content": "q"}],
            retries=0,
            tools=TOOLS,
        ))
    assert client.calls == []

    monkeypatch.setattr(config, "DISABLED_LABELS", frozenset({spec.label}))
    with pytest.raises(llm.LLMError, match="missing or disabled"):
        _run(llm.chat_single(client, spec, [{"role": "user", "content": "q"}], retries=0, tools=TOOLS))
    assert client.calls == []


def test_no_tools_unsolicited_tool_call_is_not_a_success(monkeypatch):
    spec = _install_model(monkeypatch)
    spec = config.ModelSpec(spec.label, spec.provider, spec.model, key_slot=1)
    unsolicited = {"id": "call_1", "type": "function", "function": {"name": "lookup", "arguments": "{}"}}
    client = MockClient(_response({"role": "assistant", "content": None, "tool_calls": [unsolicited]}))

    with pytest.raises(llm.LLMError, match="could not answer"):
        _run(llm.chat_single(client, spec, [{"role": "user", "content": "q"}], retries=0, tools=None))
    assert client.calls[0]["body"].get("tools") is None


def test_tools_empty_keeps_legacy_text_return(monkeypatch):
    spec = _install_model(monkeypatch)
    client = MockClient(_response({"role": "assistant", "content": "legacy"}))

    result = _run(llm.chat_single(client, spec, [{"role": "user", "content": "q"}], retries=0, tools=[]))

    assert result == "legacy"
    assert "tools" not in client.calls[0]["body"]
