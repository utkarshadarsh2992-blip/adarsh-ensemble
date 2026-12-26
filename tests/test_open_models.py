import asyncio
import json
import math

import pytest

import chat_adapter
import config
import health
import open_models


class _Client:
    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return False


class _Response:
    status_code = 200
    headers = {}
    text = ""

    def json(self):
        return {"choices": [{"message": {"content": "ok"}, "finish_reason": "stop"}],
                "usage": {"total_tokens": 9}}


class _PostingClient:
    def __init__(self):
        self.calls = []

    async def post(self, url, json=None, headers=None, timeout=None):
        self.calls.append((url, json["model"], headers["Authorization"]))
        if headers["Authorization"] == "Bearer first":
            return type("Failure", (), {"status_code": 503, "headers": {}, "text": "down",
                                         "json": lambda self: {"error": {"message": "down"}}})()
        return _Response()


@pytest.fixture(autouse=True)
def _clean_health():
    health.reset(clear_usage=True)
    health.set_stage("")
    yield
    health.reset(clear_usage=True)
    health.set_stage("")


def _run(coro):
    return asyncio.run(coro)


def _api_body(**extra):
    body = {
        "mode": "open_models",
        "text": "Explain one honest fact.",
        "source": "auto",
        "open_models": {
            "backend": "api",
            "model": "gpt-oss-120b",
            "context": 2048,
            "max_tokens": 512,
            "temperature": 0.7,
        },
    }
    body.update(extra)
    return body


def test_catalog_is_registry_projection_without_network_or_secret_leak(monkeypatch):
    monkeypatch.setenv("GROQ_API_KEY", "secret-groq-key")
    monkeypatch.setattr(open_models, "_provider_ready", lambda provider: provider == "groq")

    def no_probe(*args, **kwargs):
        raise AssertionError("catalog must not probe a provider")

    monkeypatch.setattr(open_models.llm, "make_client", no_probe)
    result = _run(chat_adapter.handle({"open_models": {"op": "models", "backend": "api"}}))
    assert set(result) == {"ok", "models"}
    row = next(item for item in result["models"] if item["id"] == "gpt-oss-120b")
    assert row == {
        "id": "gpt-oss-120b",
        "name": "gpt-oss-120b",
        "provider": "groq",
        "model": "openai/gpt-oss-120b",
        "ready": True,
    }
    assert "secret-groq-key" not in repr(result)


def test_catalog_marks_disabled_and_missing_credentials_unready(monkeypatch):
    monkeypatch.delenv("GROQ_API_KEY", raising=False)
    monkeypatch.setattr(config, "DISABLED_LABELS", frozenset({"gpt-oss-120b"}))
    result = open_models.catalog()
    row = next(item for item in result["models"] if item["id"] == "gpt-oss-120b")
    assert row["ready"] is False


def test_offline_is_explicitly_removed_and_never_falls_back():
    result = _run(chat_adapter.handle(_api_body(open_models={"backend": "offline", "model": "local-id"})))
    assert result["ok"] is False and result["code"] == "offline_removed"
    assert "model" not in result


def test_selected_model_uses_exact_provider_args_and_no_fallback(monkeypatch):
    monkeypatch.setenv("GROQ_API_KEY", "test-key")
    monkeypatch.setitem(config.REMOTE_MODE_TIMEOUTS, "standard", 42.0)
    seen = {}

    async def fake_single(client, spec, messages, **kwargs):
        seen["spec"] = spec
        seen["messages"] = messages
        seen["kwargs"] = kwargs
        return {"text": "Sir, an honest answer.", "reasoning": "The provider emitted this reasoning."}

    monkeypatch.setattr(open_models.llm, "make_client", lambda: _Client())
    monkeypatch.setattr(open_models.llm, "chat_single", fake_single)
    result = _run(chat_adapter.handle(_api_body()))
    assert result["type"] == "text"
    assert result["text"] == "Sir, an honest answer."
    assert result["reasoning"] == "The provider emitted this reasoning."
    assert result["uiMode"] == "open_models"
    assert result["openModel"] == {
        "backend": "api",
        "model": "gpt-oss-120b",
        "provider": "groq",
        "remote_model": "openai/gpt-oss-120b",
    }
    assert seen["spec"].provider == "groq"
    assert seen["spec"].model == "openai/gpt-oss-120b"
    assert seen["spec"].fallbacks == ()
    assert seen["kwargs"] == {"temperature": 0.7, "max_tokens": None, "budget": 42.0, "include_reasoning": True}


def test_history_is_bounded_and_respects_current_chat_local_only_and_private_flags(monkeypatch):
    monkeypatch.setenv("GROQ_API_KEY", "test-key")
    seen = {}

    async def fake_single(client, spec, messages, **kwargs):
        seen["prompt"] = messages
        return "ok"

    monkeypatch.setattr(open_models.llm, "make_client", lambda: _Client())
    monkeypatch.setattr(open_models.llm, "chat_single", fake_single)
    history = [
        {"role": "user", "text": "OLD " + str(i)} for i in range(40)
    ]
    history[1]["localOnly"] = True
    history[2]["personalContext"] = True
    result = _run(chat_adapter.handle(_api_body(
        history=history,
        access={"currentChat": True, "personalOnline": False},
        app_context={"records": [{"text": "UNSOLICITED_PRIVATE_RECORD", "kind": "note"}]},
        philosophy="UNSOLICITED_PHILOSOPHY",
    )))
    assert result["type"] == "text"
    assert len(seen["prompt"]) == 1 and seen["prompt"][0]["role"] == "user"
    prompt = seen["prompt"][0]["content"]
    assert "UNSOLICITED_PRIVATE_RECORD" not in prompt
    assert "UNSOLICITED_PHILOSOPHY" not in prompt
    assert "OLD 1" not in prompt and "OLD 2" not in prompt
    assert len(prompt) <= 8000
    assert prompt.count("Assistant:") + prompt.count("User:") <= 6

    seen.clear()
    _run(chat_adapter.handle(_api_body(history=history, access={"currentChat": False})))
    assert "Earlier in this chat" not in seen["prompt"][0]["content"]


@pytest.mark.parametrize("field,value", [
    ("context", True),
    ("context", 511),
    ("context", 4097),
    ("temperature", "0.7"),
    ("temperature", -0.1),
    ("temperature", 2.1),
    ("temperature", math.nan),
    ("temperature", math.inf),
])
def test_options_are_strict_and_finite(field, value):
    options = dict(_api_body()["open_models"])
    options[field] = value
    result = _run(chat_adapter.handle(_api_body(open_models=options)))
    assert result["ok"] is False
    assert result["code"] == "invalid_request"


def test_legacy_open_models_output_caps_are_ignored():
    options = open_models._options({
        "backend": "api", "model": "gpt-oss-120b", "context": 2048,
        "max_tokens": 999999, "temperature": 0.7,
    })
    assert options["max_tokens"] == 0


@pytest.mark.parametrize("body", [
    _api_body(attachments=[{"name": "x.pdf"}]),
    _api_body(source="manual", answers=[{"text": "pasted answer"}]),
    _api_body(source="hybrid", answers=[{"text": "pasted answer"}]),
])
def test_text_only_rejects_attachments_and_manual_hybrid(body):
    result = _run(chat_adapter.handle(body))
    assert result["ok"] is False and result["code"] == "invalid_request"


def test_missing_disabled_and_unready_aliases_fail_without_default(monkeypatch):
    monkeypatch.delenv("GROQ_API_KEY", raising=False)
    for alias in ("does-not-exist", "gpt-oss-120b"):
        result = _run(chat_adapter.handle(_api_body(open_models={"backend": "api", "model": alias})))
        assert result["ok"] is False and result["code"] == "model_unavailable"
    monkeypatch.setenv("GROQ_API_KEY", "test-key")
    monkeypatch.setattr(config, "DISABLED_LABELS", frozenset({"gpt-oss-120b"}))
    result = _run(chat_adapter.handle(_api_body()))
    assert result["ok"] is False and result["code"] == "model_unavailable"


def test_strict_transport_rejects_rebind_and_does_not_use_disabled_substitute(monkeypatch):
    monkeypatch.setenv("GROQ_API_KEY", "test-key")
    spec = config.use("gpt-oss-120b", "open_models", ())
    monkeypatch.setattr(config, "DISABLED_LABELS", frozenset({"gpt-oss-120b"}))
    monkeypatch.setattr(config, "DISABLED_SUBSTITUTES", {"gemini": ["gemini-3.8-flash"]})

    class _Never:
        async def post(self, *args, **kwargs):
            raise AssertionError("disabled strict selection must not call a provider")

    with pytest.raises(open_models.llm.LLMError):
        _run(open_models.llm.chat_single(_Never(), spec, [{"role": "user", "content": "q"}]))


def test_strict_transport_rotates_only_same_provider_model_keys(monkeypatch):
    monkeypatch.setenv("GROQ_API_KEY", "first")
    monkeypatch.setenv("GROQ_API_KEY_2", "second")
    client = _PostingClient()
    spec = config.use("gpt-oss-120b", "open_models", ())
    assert _run(open_models.llm.chat_single(client, spec, [{"role": "user", "content": "q"}], retries=0)) == "ok"
    assert [model for _url, model, _key in client.calls] == ["openai/gpt-oss-120b", "openai/gpt-oss-120b"]
    assert [key for _url, _model, key in client.calls] == ["Bearer first", "Bearer second"]


class _ListingResponse:
    def __init__(self, status=200, body=b"", headers=None):
        self.status_code = status
        self.body = body
        self.headers = headers or {}
        self.read = False

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return False

    async def aiter_bytes(self, chunk_size=None):
        self.read = True
        width = chunk_size or len(self.body) or 1
        for start in range(0, len(self.body), width):
            yield self.body[start:start + width]


class _ListingClient:
    def __init__(self, response, options):
        self.response = response
        self.options = options
        self.calls = []

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return False

    def stream(self, method, url, *, headers, timeout):
        self.calls.append((method, url, headers, timeout))
        return self.response


def _configured_server(monkeypatch, endpoint="https://selfhost.example.test/openai/v1"):
    original = config.PROVIDERS["open_models_server"]
    provider = original.__class__(
        "open_models_server",
        endpoint,
        "OPEN_MODELS_SERVER_API_KEY",
        optional_auth=True,
        endpoint_configured=True,
        preferred_api_key_env="ADARSH_OPEN_MODELS_SERVER_API_KEY",
    )
    monkeypatch.setitem(config.PROVIDERS, "open_models_server", provider)
    return provider


def _install_listing_client(monkeypatch, response):
    clients = []

    def factory(**options):
        client = _ListingClient(response, options)
        clients.append(client)
        return client

    monkeypatch.setattr(open_models.httpx, "AsyncClient", factory)
    return clients


def test_remote_model_list_is_bounded_parsed_and_merged_without_duplicates_or_secrets(monkeypatch):
    _configured_server(monkeypatch)
    monkeypatch.setenv("ADARSH_OPEN_MODELS_SERVER_API_KEY", "local-server-secret")
    registry = dict(config.REGISTRY)
    registry["controller-listed-server-model"] = config.ModelSpec(
        "controller-listed-server-model", "open_models_server", "remote/already-configured"
    )
    monkeypatch.setattr(config, "REGISTRY", registry)
    monkeypatch.setattr(config, "DISABLED_LABELS", frozenset({"controller-listed-server-model"}))
    payload = json.dumps({"data": [
        {"id": "qwen3.2:latest"},
        {"id": "remote/already-configured"},
        {"id": "llama-3.1/8b"},
        {"id": "unsafe model id"},
        {"id": "bad\\id"},
    ]}).encode()
    response = _ListingResponse(body=payload)
    clients = _install_listing_client(monkeypatch, response)

    result = _run(chat_adapter.handle({"open_models": {"op": "models", "backend": "api"}}))

    remote = [row for row in result["models"] if row["id"].startswith("server:")]
    assert remote == [
        {"id": "server:qwen3.2:latest", "name": "qwen3.2:latest", "provider": "open_models_server",
         "model": "qwen3.2:latest", "ready": True},
        {"id": "server:llama-3.1/8b", "name": "llama-3.1/8b", "provider": "open_models_server",
         "model": "llama-3.1/8b", "ready": True},
    ]
    assert "server_error" not in result
    assert "local-server-secret" not in repr(result)
    assert clients[0].options["verify"] is True
    assert clients[0].options["follow_redirects"] is False
    assert clients[0].options["trust_env"] is False
    assert clients[0].options["timeout"].read <= 12
    assert clients[0].calls[0][0:2] == ("GET", "https://selfhost.example.test/openai/v1/models")
    assert clients[0].calls[0][2]["Authorization"] == "Bearer local-server-secret"
    assert clients[0].calls[0][3] <= 12
    assert response.read


def test_temporary_manual_alias_does_not_interfere_with_catalog_discovery(monkeypatch):
    _configured_server(monkeypatch)
    model_id = "vendor/qwen:latest"
    temporary_alias = "manual-server:" + model_id
    registry = dict(config.REGISTRY)
    registry[temporary_alias] = config.ModelSpec(
        temporary_alias, "open_models_server", model_id, role="open_models", fallbacks=()
    )
    monkeypatch.setattr(config, "REGISTRY", registry)
    response = _ListingResponse(body=json.dumps({"data": [{"id": model_id}]}).encode())
    _install_listing_client(monkeypatch, response)

    result = _run(open_models._catalog_with_server())

    assert open_models._server_model_is_registered(model_id) is False
    assert not any(row["id"] == temporary_alias for row in result["models"])
    assert any(row["id"] == "server:" + model_id for row in result["models"])


def test_ollama_catalog_skips_models_probe(monkeypatch):
    _configured_server(monkeypatch)
    monkeypatch.setattr(config, "OPEN_MODELS_SERVER_PROTOCOL", "ollama_chat")

    async def no_probe():
        raise AssertionError("ollama_chat catalog must not request /models")

    monkeypatch.setattr(open_models, "_fetch_server_model_ids", no_probe)
    result = _run(chat_adapter.handle({"open_models": {"op": "models", "backend": "api"}}))

    assert result["ok"] is True
    assert "server_error" not in result
    assert not any(row["id"].startswith(("server:", "manual-server:")) for row in result["models"])


def test_manual_server_model_routes_without_models_probe_and_binds_only_during_chat(monkeypatch):
    endpoint = "https://tunnel.example.test/api/chat"
    _configured_server(monkeypatch, endpoint)
    monkeypatch.setattr(config, "OPEN_MODELS_SERVER_PROTOCOL", "ollama_chat")
    monkeypatch.setattr(config, "OPEN_MODELS_SERVER_SEND_MODEL", False)

    async def no_probe():
        raise AssertionError("manual model selection must not request /models")

    monkeypatch.setattr(open_models, "_fetch_server_model_ids", no_probe)
    client = _ServerPostingClient()
    monkeypatch.setattr(open_models.llm, "make_client", lambda: client)
    alias = "manual-server:vendor/qwen:latest"
    result = _run(chat_adapter.handle(_api_body(open_models={
        "backend": "api", "model": alias, "context": 2048,
        "max_tokens": 128, "temperature": 0.4,
    })))

    assert result["type"] == "text"
    assert result["openModel"] == {
        "backend": "api", "model": alias, "provider": "open_models_server",
        "remote_model": "vendor/qwen:latest",
    }
    url, payload, headers, _timeout = client.calls[0]
    assert url == endpoint
    assert payload == {
        "messages": [{"role": "user", "content": "Explain one honest fact."}],
        "stream": False,
        "options": {"temperature": 0.4},
    }
    assert "model" not in payload
    assert headers["Bypass-Tunnel-Reminder"] == "1"
    assert headers["User-Agent"] == "curl/8.0"
    assert alias not in config.REGISTRY


@pytest.mark.parametrize("model_id", ["", "bad id", "bad?query", "x" * 201, "bad\\id"])
def test_manual_server_alias_rejects_invalid_model_ids_without_network(monkeypatch, model_id):
    _configured_server(monkeypatch)

    async def no_probe():
        raise AssertionError("invalid manual model ID must be rejected before a probe")

    monkeypatch.setattr(open_models, "_fetch_server_model_ids", no_probe)
    monkeypatch.setattr(open_models.llm, "make_client", lambda: pytest.fail("invalid ID reached chat transport"))
    alias = "manual-server:" + model_id
    result = _run(chat_adapter.handle(_api_body(open_models={
        "backend": "api", "model": alias, "context": 2048,
        "max_tokens": 128, "temperature": 0.4,
    })))

    assert result["ok"] is False
    assert result["code"] == "model_unavailable"
    assert alias not in config.REGISTRY


def test_manual_server_model_has_no_cross_model_fallback_and_hides_server_errors(monkeypatch):
    _configured_server(monkeypatch, "https://tunnel.example.test/api/chat")
    monkeypatch.setattr(config, "OPEN_MODELS_SERVER_PROTOCOL", "ollama_chat")
    alias = "manual-server:private/model"
    seen_specs = []

    class _Unauthorized:
        status_code = 401
        headers = {}
        text = "server rejected secret-server-key"

        def json(self):
            return {"error": "server rejected secret-server-key"}

    class _FailingClient(_ServerPostingClient):
        async def post(self, url, json=None, headers=None, timeout=None):
            self.calls.append((url, json, headers, timeout))
            return _Unauthorized()

    client = _FailingClient()
    original_chat_single = open_models.llm.chat_single

    async def capture_spec(client_arg, spec, messages, **kwargs):
        seen_specs.append(spec)
        return await original_chat_single(client_arg, spec, messages, **kwargs)

    monkeypatch.setattr(open_models.llm, "chat_single", capture_spec)
    monkeypatch.setattr(open_models.llm, "make_client", lambda: client)
    result = _run(chat_adapter.handle(_api_body(open_models={
        "backend": "api", "model": alias, "context": 2048,
        "max_tokens": 128, "temperature": 0.4,
    })))

    assert result["ok"] is False and result["code"] == "model_error"
    assert "secret-server-key" not in repr(result)
    assert len(client.calls) == 1
    assert len(seen_specs) == 1
    assert seen_specs[0].provider == "open_models_server"
    assert seen_specs[0].model == "private/model"
    assert seen_specs[0].role == "open_models"
    assert seen_specs[0].fallbacks == ()
    assert alias not in config.REGISTRY


def test_server_list_parser_supports_models_shape_and_enforces_strict_limits():
    assert open_models._parse_server_model_ids(json.dumps({"models": [
        {"name": "org/model:latest"}, {"id": "fallback-id"}, {"name": "bad id"},
    ]}).encode()) == ["org/model:latest", "fallback-id"]
    with pytest.raises(ValueError):
        open_models._parse_server_model_ids(json.dumps({"data": [{"id": f"m{i}"} for i in range(101)]}).encode())
    assert open_models._parse_server_model_ids(json.dumps({"data": [{"id": "x" * 201}]}).encode()) == []


def test_server_list_response_over_one_mib_is_rejected_without_exposing_body(monkeypatch):
    _configured_server(monkeypatch)
    secret = "server-response-secret"
    body = b"{" + secret.encode() + b" " * open_models.SERVER_LIST_MAX_BYTES
    response = _ListingResponse(body=body)
    _install_listing_client(monkeypatch, response)

    result = _run(chat_adapter.handle({"open_models": {"op": "models", "backend": "api"}}))

    assert result["ok"] is True
    assert result["server_error"] == open_models.SERVER_LIST_ERROR
    assert secret not in repr(result)


def test_server_list_failure_returns_safe_bounded_error_and_preserves_controller_catalog(monkeypatch):
    _configured_server(monkeypatch)
    secret = "gsk_secret_server_key"
    monkeypatch.setenv("ADARSH_OPEN_MODELS_SERVER_API_KEY", secret)
    response = _ListingResponse(status=503, body=secret.encode())
    clients = _install_listing_client(monkeypatch, response)

    result = _run(chat_adapter.handle({"open_models": {"op": "models", "backend": "api"}}))

    assert result["ok"] is True
    assert any(row["id"] == "gpt-oss-120b" for row in result["models"])
    assert result["server_error"] == open_models.SERVER_LIST_ERROR
    assert len(result["server_error"]) <= 200
    assert secret not in repr(result)
    assert not response.read
    assert len(clients) == 1


def test_server_model_redirect_is_not_followed_and_error_does_not_leak_location_or_body(monkeypatch):
    _configured_server(monkeypatch)
    secret = "local-secret-value"
    monkeypatch.setenv("ADARSH_OPEN_MODELS_SERVER_API_KEY", secret)
    response = _ListingResponse(
        status=302,
        body=secret.encode(),
        headers={"location": "https://attacker.invalid/steal?key=" + secret},
    )
    clients = _install_listing_client(monkeypatch, response)

    result = _run(chat_adapter.handle({"open_models": {"op": "models", "backend": "api"}}))

    assert result["server_error"] == open_models.SERVER_LIST_ERROR
    assert len(clients[0].calls) == 1
    assert clients[0].calls[0][1] == "https://selfhost.example.test/openai/v1/models"
    assert clients[0].options["follow_redirects"] is False
    assert secret not in repr(result)
    assert "attacker.invalid" not in repr(result)
    assert not response.read


def test_dynamic_server_selection_routes_exact_fresh_id_with_no_model_fallback(monkeypatch):
    _configured_server(monkeypatch)
    monkeypatch.setenv("ADARSH_OPEN_MODELS_SERVER_API_KEY", "local-key")
    fetches = []

    async def current_ids():
        fetches.append(True)
        return ["vendor/qwen:latest"]

    monkeypatch.setattr(open_models, "_fetch_server_model_ids", current_ids)
    seen_specs = []
    original_chat_single = open_models.llm.chat_single

    async def capture_spec(client, spec, messages, **kwargs):
        seen_specs.append(spec)
        return await original_chat_single(client, spec, messages, **kwargs)

    monkeypatch.setattr(open_models.llm, "chat_single", capture_spec)
    client = _ServerPostingClient()
    monkeypatch.setattr(open_models.llm, "make_client", lambda: client)
    result = _run(chat_adapter.handle(_api_body(open_models={
        "backend": "api", "model": "server:vendor/qwen:latest", "context": 2048,
        "max_tokens": 512, "temperature": 0.7,
    })))

    assert result["type"] == "text"
    assert result["openModel"] == {
        "backend": "api", "model": "server:vendor/qwen:latest", "provider": "open_models_server",
        "remote_model": "vendor/qwen:latest",
    }
    assert fetches == [True]
    assert len(seen_specs) == 1
    assert seen_specs[0].model == "vendor/qwen:latest"
    assert seen_specs[0].provider == "open_models_server"
    assert seen_specs[0].role == "open_models"
    assert seen_specs[0].fallbacks == ()
    assert client.calls[0][0].endswith("/chat/completions")
    assert client.calls[0][1]["model"] == "vendor/qwen:latest"
    assert client.calls[0][2] == {"Authorization": "Bearer local-key"}
    assert "server:vendor/qwen:latest" not in config.REGISTRY


def test_dynamic_server_selection_rejects_id_not_in_live_allowlist_before_chat(monkeypatch):
    _configured_server(monkeypatch)

    async def current_ids():
        return ["allowed/model"]

    monkeypatch.setattr(open_models, "_fetch_server_model_ids", current_ids)

    def no_client():
        raise AssertionError("unlisted ID must be rejected before provider transport")

    monkeypatch.setattr(open_models.llm, "make_client", no_client)
    result = _run(chat_adapter.handle(_api_body(open_models={
        "backend": "api", "model": "server:spoofed/model", "context": 2048,
        "max_tokens": 512, "temperature": 0.7,
    })))

    assert result["ok"] is False
    assert result["code"] == "model_unavailable"
    assert "server:spoofed/model" not in config.REGISTRY


class _ServerPostingClient:
    def __init__(self):
        self.calls = []

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return False

    async def post(self, url, json=None, headers=None, timeout=None):
        self.calls.append((url, json, headers, timeout))
        return _Response()
