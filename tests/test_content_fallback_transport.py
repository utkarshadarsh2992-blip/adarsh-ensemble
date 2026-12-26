"""Focused contracts for the opt-in Kimi/Gemini content writer path."""
import asyncio
import json
from dataclasses import replace

import httpx
import pytest

import config
import health
import llm


QUESTION = [{"role": "user", "content": "Write a short lunar exploration script."}]


def response(text="ok"):
    return httpx.Response(200, json={
        "choices": [{"message": {"content": text}, "finish_reason": "stop"}],
        "usage": {"total_tokens": 11},
    })


def failure(code=503):
    return httpx.Response(code, json={"error": {"message": f"HTTP {code}"}})


class Client:
    def __init__(self, script):
        self.script = dict(script)
        self.calls = []

    async def post(self, url, *, json, headers, timeout):
        key = headers.get("Authorization", "").removeprefix("Bearer ")
        self.calls.append({"model": json["model"], "key": key, "timeout": timeout})
        item = self.script.get((json["model"], key), response())
        if isinstance(item, BaseException):
            raise item
        return item


@pytest.fixture(autouse=True)
def clean(monkeypatch, tmp_path):
    monkeypatch.setattr(health, "STATE_FILE", str(tmp_path / "usage.json"))
    for name in config.SECRET_ENVS:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(config, "DISABLED_LABELS", frozenset())
    monkeypatch.setattr(config, "DISABLED_PROVIDERS", frozenset(), raising=False)
    health.reset(clear_usage=True)
    yield
    health.reset(clear_usage=True)


def keys(monkeypatch, provider, slots=(1, 2, 3)):
    env = config.PROVIDERS[provider].api_key_env
    for slot in slots:
        monkeypatch.setenv(config.slot_env(env, slot), f"{provider}-key-{slot}")


def run(coro):
    return asyncio.run(coro)


def content_spec(alias="kimi-k3.1-pro"):
    return config.ModelSpec(alias, config.REGISTRY[alias].provider, config.REGISTRY[alias].model)


def test_all_three_primary_slots_fail_before_reciprocal_fallback(monkeypatch):
    keys(monkeypatch, "nvidia")
    keys(monkeypatch, "gemini")
    primary = content_spec()
    client = Client({
        (primary.model, "nvidia-key-1"): failure(),
        (primary.model, "nvidia-key-2"): failure(),
        (primary.model, "nvidia-key-3"): failure(),
        (config.REGISTRY["gemini-3.8-flash"].model, "gemini-key-1"): response("Gemini winner"),
    })

    result = run(llm.chat_single(client, primary, QUESTION, retries=0,
                                 unlimited_response_wait=True))

    assert result["text"] == "Gemini winner"
    assert result["used"] == "gemini-3.8-flash"
    assert result["provider"] == "gemini"
    assert result["model"] == config.REGISTRY["gemini-3.8-flash"].model
    assert result["fallback"] is True
    assert [call["key"] for call in client.calls] == [
        "nvidia-key-1", "nvidia-key-2", "nvidia-key-3", "gemini-key-1"
    ]


def test_primary_second_slot_success_never_calls_other_provider(monkeypatch):
    keys(monkeypatch, "nvidia")
    keys(monkeypatch, "gemini")
    primary = content_spec()
    client = Client({
        (primary.model, "nvidia-key-1"): failure(),
        (primary.model, "nvidia-key-2"): response("NVIDIA key two"),
    })

    result = run(llm.chat_single(client, primary, QUESTION, retries=0,
                                 unlimited_response_wait=True))

    assert result["used"] == "kimi-k3.1-pro" and result["fallback"] is False
    assert [call["key"] for call in client.calls] == ["nvidia-key-1", "nvidia-key-2"]


def test_missing_and_cooled_primary_slots_are_recorded_without_live_calls(monkeypatch):
    keys(monkeypatch, "nvidia", (1, 3))
    keys(monkeypatch, "gemini", (1,))
    primary = content_spec()
    health.cooldown_key(config.keyed(config.REGISTRY[primary.label], 3), 3600)
    client = Client({
        (primary.model, "nvidia-key-1"): failure(),
        (config.REGISTRY["gemini-3.8-flash"].model, "gemini-key-1"): response("fallback"),
    })

    result = run(llm.chat_single(client, primary, QUESTION, retries=0,
                                 unlimited_response_wait=True))

    assert result["fallback"] is True
    assert [call["key"] for call in client.calls] == ["nvidia-key-1", "gemini-key-1"]


def test_disabled_reciprocal_alias_is_not_called(monkeypatch):
    keys(monkeypatch, "nvidia")
    keys(monkeypatch, "gemini")
    monkeypatch.setattr(config, "DISABLED_LABELS", frozenset({"gemini-3.8-flash"}))
    primary = content_spec()
    client = Client({(primary.model, f"nvidia-key-{slot}"): failure() for slot in (1, 2, 3)})

    with pytest.raises(llm.KeySlotsExhausted) as exc:
        run(llm.chat_single(client, primary, QUESTION, retries=0,
                            unlimited_response_wait=True))
    assert "disabled" in str(exc.value)
    assert all(call["model"] == primary.model for call in client.calls)


def test_cancelled_primary_request_does_not_fallback(monkeypatch):
    keys(monkeypatch, "nvidia")
    keys(monkeypatch, "gemini")
    primary = content_spec()
    client = Client({(primary.model, "nvidia-key-1"): asyncio.CancelledError()})

    with pytest.raises(asyncio.CancelledError):
        run(llm.chat_single(client, primary, QUESTION, retries=0,
                            unlimited_response_wait=True))
    assert len(client.calls) == 1


def test_content_mode_has_no_read_or_mode_deadline_but_transport_phases_are_finite(monkeypatch):
    keys(monkeypatch, "nvidia", (1,))
    primary = content_spec()
    client = Client({(primary.model, "nvidia-key-1"): response("unlimited wait")})
    with config.mode_timeout_scope("standard"):
        result = run(llm.chat_single(client, primary, QUESTION, retries=0, budget=0.001,
                                     unlimited_response_wait=True))

    timeout = client.calls[0]["timeout"]
    assert result["text"] == "unlimited wait"
    assert isinstance(timeout, httpx.Timeout)
    assert timeout.read is None
    assert timeout.connect is not None and timeout.write is not None and timeout.pool is not None


def test_one_switch_can_be_pinned_without_ping_pong(monkeypatch):
    keys(monkeypatch, "nvidia")
    keys(monkeypatch, "gemini", (1,))
    primary = content_spec()
    gemini = content_spec("gemini-3.8-flash")
    client = Client({
        (primary.model, "nvidia-key-1"): failure(),
        (primary.model, "nvidia-key-2"): failure(),
        (primary.model, "nvidia-key-3"): failure(),
        (config.REGISTRY["gemini-3.8-flash"].model, "gemini-key-1"): response("winner"),
    })
    first = run(llm.chat_single(client, primary, QUESTION, retries=0,
                                unlimited_response_wait=True))
    second = run(llm.chat_single(client, gemini, QUESTION, retries=0,
                                 unlimited_response_wait=True,
                                 allow_reciprocal_fallback=False))

    assert first["fallback"] is True and second["used"] == "gemini-3.8-flash"
    assert [call["key"] for call in client.calls].count("nvidia-key-1") == 1


def test_ordinary_chat_single_contract_and_timeout_are_unchanged(monkeypatch):
    keys(monkeypatch, "groq", (1,))
    spec = config.ModelSpec("ordinary-single-test", "groq", "test/model")
    monkeypatch.setitem(config.REGISTRY, spec.label, spec)
    client = Client({(spec.model, "groq-key-1"): response("ordinary")})

    result = run(llm.chat_single(client, spec, QUESTION, retries=0))

    assert result == "ordinary"
    assert client.calls[0]["timeout"] == config.model_timeout(spec)
    assert "used" not in result if isinstance(result, dict) else True


def test_gemini_rotates_three_slots_before_kimi_fallback(monkeypatch):
    keys(monkeypatch, "gemini")
    keys(monkeypatch, "nvidia", (1,))
    primary = content_spec("gemini-3.8-flash")
    client = Client({(primary.model, f"gemini-key-{slot}"): failure() for slot in (1, 2, 3)})
    result = run(llm.chat_single(client, primary, QUESTION, retries=0, unlimited_response_wait=True))
    assert result["used"] == "kimi-k3.1-pro"
    assert result["fallback_from"] == "gemini-3.8-flash"
    assert [c["key"] for c in client.calls] == ["gemini-key-1", "gemini-key-2", "gemini-key-3", "nvidia-key-1"]


def test_missing_all_primary_keys_can_use_exact_counterpart(monkeypatch):
    keys(monkeypatch, "gemini", (1,))
    result = run(llm.chat_single(Client({}), content_spec(), QUESTION, retries=0, unlimited_response_wait=True))
    assert result["used"] == "gemini-3.8-flash"
    assert result["fallback"] is True


@pytest.mark.parametrize("replacement", ["provider", "wire"])
def test_remapped_counterpart_cannot_become_writer_fallback(monkeypatch, replacement):
    keys(monkeypatch, "nvidia")
    keys(monkeypatch, "gemini")
    keys(monkeypatch, "groq")
    original = config.REGISTRY["gemini-3.8-flash"]
    wrong = replace(original, provider="groq", model="openai/gpt-oss-120b") if replacement == "provider" else replace(original, model="other/gemini")
    monkeypatch.setitem(config.REGISTRY, "gemini-3.8-flash", wrong)
    primary = content_spec()
    client = Client({(primary.model, f"nvidia-key-{slot}"): failure() for slot in (1, 2, 3)})
    with pytest.raises(llm.KeySlotsExhausted, match="identity changed"):
        run(llm.chat_single(client, primary, QUESTION, retries=0, unlimited_response_wait=True))
    assert len(client.calls) == 3
    assert all(c["model"] == primary.model for c in client.calls)


def test_malformed_primary_responses_do_not_trigger_other_writer(monkeypatch):
    keys(monkeypatch, "nvidia")
    keys(monkeypatch, "gemini")
    primary = content_spec()
    client = Client({(primary.model, f"nvidia-key-{slot}"): httpx.Response(200, json={"choices": []})
                     for slot in (1, 2, 3)})
    with pytest.raises(llm.KeySlotsExhausted) as caught:
        run(llm.chat_single(client, primary, QUESTION, retries=0, unlimited_response_wait=True))
    assert caught.value.fallbackable is False
    assert len(client.calls) == 3
    assert all(c["model"] == primary.model for c in client.calls)
