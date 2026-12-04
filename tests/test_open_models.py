import asyncio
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


def test_offline_is_explicit_local_only_and_never_falls_back():
    result = _run(chat_adapter.handle(_api_body(open_models={"backend": "offline", "model": "local-id"})))
    assert result["ok"] is False and result["code"] == "local_only"
    assert "model" not in result


def test_selected_model_uses_exact_provider_args_and_no_fallback(monkeypatch):
    monkeypatch.setenv("GROQ_API_KEY", "test-key")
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
    assert seen["kwargs"] == {"temperature": 0.7, "max_tokens": 512, "budget": config.STANDARD_TIMEOUT_S, "include_reasoning": True}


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
    ("max_tokens", False),
    ("max_tokens", 0),
    ("max_tokens", 2049),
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
