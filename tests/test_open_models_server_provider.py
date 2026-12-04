import asyncio
import json
import os
from pathlib import Path

import pytest

import config
import controller_config as controller
import health
import llm


ROOT = Path(__file__).resolve().parents[1]


def _document(**changes):
    models = [
        {
            "label": spec.label,
            "provider": spec.provider,
            "model": spec.model,
            "enabled": True,
            "extra": dict(spec.extra),
        }
        for spec in config.REGISTRY.values()
        if spec.provider != "open_models_server"
    ]
    doc = {
        "schema_version": 1,
        "providers": {
            "groq": {"base_url": "https://api.groq.com/openai/v1"},
            "openrouter": {"base_url": "https://openrouter.ai/api/v1"},
            "gemini": {"base_url": "https://generativelanguage.googleapis.com/v1beta/openai"},
            "nvidia": {"base_url": "https://integrate.api.nvidia.com/v1"},
            "cloudflare": {"base_url": "https://api.cloudflare.com/client/v4/accounts/{CLOUDFLARE_ACCOUNT_ID}/ai/v1"},
        },
        "models": models,
        "routes": {},
        "quality": {},
        "limits": {},
    }
    doc.update(changes)
    return doc


@pytest.fixture(autouse=True)
def restore_runtime(monkeypatch):
    monkeypatch.delenv("OPEN_MODELS_SERVER_API_KEY", raising=False)
    monkeypatch.delenv("ADARSH_OPEN_MODELS_SERVER_API_KEY", raising=False)
    controller.restore_bundled_for_test()
    health.reset(clear_usage=True)
    yield
    controller.restore_bundled_for_test()
    health.reset(clear_usage=True)


def test_open_models_server_url_accepts_https_custom_hosts_ports_and_loopback_http():
    accepted = (
        "https://laptop.example.test/v1",
        "https://tailnet.example.test:8443/openai/v1",
        "https://10.0.0.8:9443/llama.cpp/v1",
        "http://localhost:11434/v1",
        "http://127.0.0.1:8080/v1",
        "http://[::1]:11434/v1",
    )
    for url in accepted:
        assert controller.validate_document(_document(providers={"open_models_server": {"base_url": url}}))["providers"]["open_models_server"]["base_url"] == url


def test_open_models_server_url_rejects_lan_http_ambiguity_and_unsafe_components():
    rejected = (
        "http://192.168.1.20:11434/v1",
        "http://10.0.0.8/v1",
        "https://user:pass@laptop.example/v1",
        "https://laptop.example:0/v1",
        "https://laptop.example:65536/v1",
        "https://laptop.example/v1?key=secret",
        "https://laptop.example/v1#fragment",
        "https://laptop.example/openai/../v1",
        "https://laptop.example/openai/%2fsecret",
        "https://laptop.example/v1/chat/completions",
        "https://laptop.example\\v1",
        "https://laptop.example:bad/v1",
    )
    for url in rejected:
        with pytest.raises(controller.ControllerConfigError):
            controller.validate_document(_document(providers={"open_models_server": {"base_url": url}}))


def test_existing_fixed_cloud_provider_rules_remain_unchanged():
    for url in (
        "http://api.groq.com/openai/v1",
        "https://evil.example/openai/v1",
        "https://user@api.groq.com/openai/v1",
        "https://api.groq.com:443/openai/v1",
        "https://api.groq.com/openai/../v1",
        "https://api.groq.com/openai/v1/chat/completions",
    ):
        with pytest.raises(controller.ControllerConfigError):
            controller.validate_document(_document(providers={"groq": {"base_url": url}}))


def test_controller_applies_custom_endpoint_and_exact_model_alias_without_rebinding(tmp_path):
    alias = "ollama/qwen3.2:latest"
    doc = _document(
        providers={"open_models_server": {"base_url": "https://laptop.example.test:8443/v1"}},
        models=[
            *_document()["models"],
            {"label": "laptop-qwen", "provider": "open_models_server", "model": alias, "enabled": True, "extra": {}},
        ],
    )
    path = tmp_path / "controller.json"
    path.write_text(json.dumps(doc), encoding="utf-8")
    result = controller.apply_files(str(path))
    assert result["active"] is True
    assert config.PROVIDERS["open_models_server"].base_url == "https://laptop.example.test:8443/v1"
    assert config.PROVIDERS["open_models_server"].endpoint_configured is True
    assert config.PROVIDERS["open_models_server"].optional_auth is True
    assert config.REGISTRY["laptop-qwen"].model == alias
    assert config.REGISTRY["laptop-qwen"].fallbacks == ()


def test_optional_auth_slot_is_ready_without_fake_key_but_unconfigured_default_is_not():
    provider = config.PROVIDERS["open_models_server"]
    assert provider.optional_auth is True
    assert provider.key(1) == ""
    assert provider.endpoint_configured is False
    assert provider.slots() == []
    assert health.available(config.ModelSpec("laptop", "open_models_server", "qwen"))[0] is False

    configured = provider.__class__(
        provider.name,
        "http://127.0.0.1:11434/v1",
        provider.api_key_env,
        optional_auth=True,
        endpoint_configured=True,
    )
    config.PROVIDERS["open_models_server"] = configured
    spec = config.ModelSpec("laptop", "open_models_server", "qwen")
    assert configured.key(1) == ""
    assert configured.slots() == [1]
    assert health.available(spec)[0] is True
    assert health.capture_request_context(spec, "", {})[2]


def test_local_server_key_is_preferred_slot_one_without_losing_controller_slots(monkeypatch):
    provider = config.PROVIDERS["open_models_server"]
    configured = provider.__class__(
        provider.name,
        "https://laptop.example.test/v1",
        provider.api_key_env,
        optional_auth=True,
        endpoint_configured=True,
        preferred_api_key_env="ADARSH_OPEN_MODELS_SERVER_API_KEY",
    )
    monkeypatch.setitem(config.PROVIDERS, "open_models_server", configured)
    monkeypatch.setenv("ADARSH_OPEN_MODELS_SERVER_API_KEY", "local-preferred")
    monkeypatch.setenv("OPEN_MODELS_SERVER_API_KEY", "legacy-slot-one")
    monkeypatch.setenv("OPEN_MODELS_SERVER_API_KEY_2", "controller-slot-two")
    monkeypatch.setenv("OPEN_MODELS_SERVER_API_KEY_3", "controller-slot-three")

    assert configured.slots() == [1, 2, 3]
    assert configured.key(1) == "local-preferred"
    assert configured.key(2) == "controller-slot-two"
    assert configured.key(3) == "controller-slot-three"
    assert "ADARSH_OPEN_MODELS_SERVER_API_KEY" in config.SECRET_ENVS
    assert config.PROVIDERS["groq"].key(1) == ""

    monkeypatch.delenv("ADARSH_OPEN_MODELS_SERVER_API_KEY")
    assert configured.key(1) == "legacy-slot-one"


def test_optional_auth_uses_configured_key_slot_and_tracks_no_auth_generation(monkeypatch):
    provider = config.PROVIDERS["open_models_server"]
    configured = provider.__class__(
        provider.name,
        "http://127.0.0.1:11434/v1",
        provider.api_key_env,
        optional_auth=True,
        endpoint_configured=True,
    )
    monkeypatch.setitem(config.PROVIDERS, "open_models_server", configured)
    monkeypatch.setenv("OPEN_MODELS_SERVER_API_KEY_2", "mock-open-models-slot-2")
    assert configured.slots() == [2]
    assert health.available(config.ModelSpec("laptop", "open_models_server", "qwen"))[0] is True

    monkeypatch.delenv("OPEN_MODELS_SERVER_API_KEY_2", raising=False)
    health.reset(clear_usage=True)
    spec = config.ModelSpec("laptop", "open_models_server", "qwen")
    health.note_request(spec)
    health.success(spec, 7)
    rows = next(p for p in health.report()["providers"] if p["id"] == "open_models_server")["keys"]
    active = next(row for row in rows if row.get("active"))
    assert active["set"] is True
    assert active["generation"]
    assert active["req"] == 1 and active["tok"] == 7


def test_other_provider_key_requirements_and_credential_inventory_stay_strict():
    assert not config.PROVIDERS["groq"].optional_auth
    assert health.available(config.ModelSpec("groq", "groq", "openai/model"))[0] is False
    assert "OPEN_MODELS_SERVER_API_KEY" in config.SECRET_ENVS
    assert "OPEN_MODELS_SERVER_API_KEY_2" in config.SECRET_ENVS
    assert "OPEN_MODELS_SERVER_API_KEY_3" in config.SECRET_ENVS
    assert "ADARSH_OPEN_MODELS_SERVER_API_KEY" in config.SECRET_ENVS
    import android_entry

    assert "ADARSH_OPEN_MODELS_SERVER_API_KEY" in android_entry.KEY_NAMES
    secure_keys = (ROOT / "android/app/src/main/java/app/adarsh/ensemble/SecureKeys.kt").read_text()
    assert "LOCAL_OPEN_MODELS_SERVER_API_KEY" in secure_keys


class _ChatResponse:
    status_code = 200
    headers = {}
    text = ""

    def json(self):
        return {
            "choices": [{"message": {"content": "server answer"}, "finish_reason": "stop"}],
            "usage": {"total_tokens": 3},
        }


class _ChatClient:
    def __init__(self):
        self.calls = []

    async def post(self, url, *, json, headers, timeout):
        self.calls.append((url, json, headers, timeout))
        return _ChatResponse()


class _OllamaResponse:
    status_code = 200
    headers = {}
    text = ""

    def json(self):
        return {
            "message": {"content": "Ollama answer", "thinking": "Ollama reasoning"},
            "done_reason": "stop",
            "prompt_eval_count": 4,
            "eval_count": 7,
        }


class _OllamaClient:
    def __init__(self):
        self.calls = []

    async def post(self, url, *, json, headers, timeout):
        self.calls.append((url, json, headers, timeout))
        return _OllamaResponse()


@pytest.mark.parametrize("key, expected_headers", [(None, {}), ("server-secret", {"Authorization": "Bearer server-secret"})])
def test_chat_single_uses_configured_server_exactly_and_only_sends_optional_key(monkeypatch, key, expected_headers):
    monkeypatch.setattr(config, "OPEN_MODELS_SERVER_PROTOCOL", "openai")
    alias = "laptop-qwen-transport"
    remote_model = "qwen3.2:latest"
    endpoint = "https://laptop.example.test:8443/openai/v1"
    monkeypatch.setitem(
        config.PROVIDERS,
        "open_models_server",
        config.PROVIDERS["open_models_server"].__class__(
            "open_models_server",
            endpoint,
            "OPEN_MODELS_SERVER_API_KEY",
            optional_auth=True,
            endpoint_configured=True,
        ),
    )
    monkeypatch.setitem(
        config.REGISTRY,
        alias,
        config.ModelSpec(alias, "open_models_server", remote_model, extra={"reasoning_effort": "high"}),
    )
    if key is None:
        monkeypatch.delenv("OPEN_MODELS_SERVER_API_KEY", raising=False)
    else:
        monkeypatch.setenv("OPEN_MODELS_SERVER_API_KEY", key)

    client = _ChatClient()
    spec = config.ModelSpec(alias, "open_models_server", remote_model)
    assert asyncio.run(llm.chat_single(client, spec, [{"role": "user", "content": "hello"}],
                                       temperature=None, max_tokens=32, retries=0)) == "server answer"
    assert len(client.calls) == 1
    url, payload, headers, _timeout = client.calls[0]
    assert url == f"{endpoint}/chat/completions"
    assert payload["model"] == remote_model
    assert headers == expected_headers


@pytest.mark.parametrize("send_model", [False, True])
def test_ollama_chat_uses_exact_api_chat_request_and_maps_reasoning_and_usage(monkeypatch, send_model):
    alias = "manual-server:qwen3.2:latest"
    model_id = "qwen3.2:latest"
    endpoint = "https://tunnel.example.test:8443/api/chat"
    provider = config.PROVIDERS["open_models_server"].__class__(
        "open_models_server", endpoint, "OPEN_MODELS_SERVER_API_KEY", optional_auth=True,
        endpoint_configured=True, preferred_api_key_env="ADARSH_OPEN_MODELS_SERVER_API_KEY",
    )
    monkeypatch.setitem(config.PROVIDERS, "open_models_server", provider)
    monkeypatch.setitem(config.REGISTRY, alias, config.ModelSpec(
        alias, "open_models_server", model_id, role="open_models", fallbacks=(),
    ))
    monkeypatch.setattr(config, "OPEN_MODELS_SERVER_PROTOCOL", "ollama_chat")
    monkeypatch.setattr(config, "OPEN_MODELS_SERVER_SEND_MODEL", send_model)
    monkeypatch.setenv("ADARSH_OPEN_MODELS_SERVER_API_KEY", "ollama-test-key")
    client = _OllamaClient()

    result = asyncio.run(llm.chat_single(
        client, config.ModelSpec(alias, "open_models_server", model_id, role="open_models"),
        [{"role": "user", "content": "Hi"}], temperature=0.35, max_tokens=128,
        retries=0, include_reasoning=True,
    ))

    assert result == {"text": "Ollama answer", "reasoning": "Ollama reasoning"}
    assert len(client.calls) == 1
    url, payload, headers, _timeout = client.calls[0]
    assert url == endpoint
    expected_payload = {
        "messages": [{"role": "user", "content": "Hi"}],
        "stream": False,
        "options": {"num_predict": 128, "temperature": 0.35},
    }
    if send_model:
        expected_payload["model"] = model_id
    assert payload == expected_payload
    assert headers == {
        "Authorization": "Bearer ollama-test-key",
        "Bypass-Tunnel-Reminder": "1",
        "User-Agent": "curl/8.0",
    }
    provider_report = next(row for row in health.report()["providers"] if row["id"] == "open_models_server")
    assert provider_report["tok"] == 11


def test_android_entry_protocol_settings_are_local_and_strict(monkeypatch):
    import android_entry

    monkeypatch.setattr(config, "OPEN_MODELS_SERVER_PROTOCOL", "openai")
    monkeypatch.setattr(config, "OPEN_MODELS_SERVER_SEND_MODEL", False)
    assert android_entry.set_open_models_server_protocol("ollama_chat", True) is True
    assert config.OPEN_MODELS_SERVER_PROTOCOL == "ollama_chat"
    assert config.OPEN_MODELS_SERVER_SEND_MODEL is True

    assert android_entry.set_open_models_server_protocol("custom", False) is False
    assert android_entry.set_open_models_server_protocol("openai", 1) is False
    assert config.OPEN_MODELS_SERVER_PROTOCOL == "ollama_chat"
    assert config.OPEN_MODELS_SERVER_SEND_MODEL is True


def test_chat_single_rejects_arbitrary_model_override_without_transport(monkeypatch):
    alias = "laptop-qwen-transport-mismatch"
    endpoint = "https://laptop.example.test:8443/openai/v1"
    monkeypatch.setitem(
        config.PROVIDERS,
        "open_models_server",
        config.PROVIDERS["open_models_server"].__class__(
            "open_models_server",
            endpoint,
            "OPEN_MODELS_SERVER_API_KEY",
            optional_auth=True,
            endpoint_configured=True,
        ),
    )
    monkeypatch.setitem(
        config.REGISTRY,
        alias,
        config.ModelSpec(alias, "open_models_server", "configured-model"),
    )
    client = _ChatClient()
    with pytest.raises(llm.LLMError, match="selected model changed"):
        asyncio.run(llm.chat_single(
            client,
            config.ModelSpec(alias, "open_models_server", "arbitrary-request-model"),
            [{"role": "user", "content": "hello"}],
            retries=0,
        ))
    assert client.calls == []
