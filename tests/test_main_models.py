import asyncio
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
os.environ["USAGE_FILE"] = "/tmp/usage-main-model-test.json"
import chat_adapter  # noqa: E402
import config  # noqa: E402
import llm  # noqa: E402
import main_models  # noqa: E402
import standard_agent  # noqa: E402


def run(coro):
    return asyncio.run(coro)


@pytest.fixture(autouse=True)
def clear_keys(monkeypatch):
    for name in config.SECRET_ENVS:
        monkeypatch.delenv(name, raising=False)


def test_main_catalog_is_registry_only_and_excludes_open_models_server_entries(monkeypatch):
    monkeypatch.setenv("GROQ_API_KEY", "catalog-secret-must-not-leak")
    result = main_models.catalog()
    assert result["ok"] is True
    assert any(row["id"] == "gpt-oss-120b" and row["ready"] for row in result["models"])
    assert all(row["provider"] != "open_models_server" for row in result["models"])
    assert all(not row["id"].startswith(("server:", "manual-server:", "offline:")) for row in result["models"])
    assert "catalog-secret-must-not-leak" not in repr(result)
    with pytest.raises(main_models.ModelSelectionError):
        main_models.resolve("server:qwen3.6:35b")


def test_selected_other_provider_calls_one_exact_registry_model(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "gemini-test-key")
    captured = {}

    class Client:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

    async def strict_call(client, spec, messages, **kwargs):
        captured["spec"] = spec
        captured["messages"] = messages
        captured["kwargs"] = kwargs
        return "Exact Gemini answer"

    monkeypatch.setattr(standard_agent, "_client", lambda: Client())
    monkeypatch.setattr(llm, "chat_single", strict_call)
    monkeypatch.setattr(llm, "chat", lambda *a, **k: pytest.fail("cross-model chat fallback must not run"))

    result = run(standard_agent.answer(
        [{"role": "system", "content": "Answer clearly."}, {"role": "user", "content": "Explain a stable fact."}],
        tools=False, web=False, question="Explain a stable fact.", model_label="gemini-3.8-flash",
    ))

    assert result["text"] == "Exact Gemini answer"
    assert result["used"] == "gemini-3.8-flash"
    assert captured["spec"].provider == "gemini"
    assert captured["spec"].model == config.REGISTRY["gemini-3.8-flash"].model
    assert captured["spec"].fallbacks == ()


def test_selected_unapproved_provider_does_not_receive_chat_history(monkeypatch):
    monkeypatch.setenv("NVIDIA_API_KEY", "nvidia-test-key")
    monkeypatch.setattr(config, "DISABLED_LABELS", frozenset())
    captured = {}

    async def fake_quick(text, extra, *args, **kwargs):
        captured["model_label"] = kwargs.get("model_label")
        captured["extra"] = extra
        return {"type": "text", "text": "Pinned answer"}

    monkeypatch.setattr(chat_adapter, "_quick_reply", fake_quick)
    reply = run(chat_adapter.handle({
        "mode": "standard",
        "main_model": "nv-nemotron-ultra",
        "text": "Explain quantum physics",
        "history": [{"role": "user", "text": "PRIVATE-CHAT-CONTENT"}],
        "access": {"currentChat": True},
        "source": "auto",
        "reply": {"research": "off"},
    }))

    assert reply[0]["text"] == "Pinned answer"
    assert captured["model_label"] == "nv-nemotron-ultra"
    assert "PRIVATE-CHAT-CONTENT" not in captured["extra"]
