import asyncio
import json
import os
import sys
from pathlib import Path

import httpx
import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("USAGE_FILE", "/tmp/usage-qwen-primary-test.json")

import config  # noqa: E402
import controller_config as controller  # noqa: E402
import llm  # noqa: E402
import main_models  # noqa: E402


def run(coro):
    return asyncio.run(coro)


@pytest.fixture(autouse=True)
def clean_runtime(monkeypatch):
    for name in config.SECRET_ENVS:
        monkeypatch.delenv(name, raising=False)
    controller.restore_bundled_for_test()
    yield
    controller.restore_bundled_for_test()


def _document(**changes):
    models = [
        {"label": spec.label, "provider": spec.provider, "model": spec.model,
         "enabled": True, "extra": dict(spec.extra)}
        for label, spec in config.REGISTRY.items() if label not in config.OWN_QWEN_LABELS
    ]
    doc = {
        "schema_version": 1,
        "providers": {},
        "models": models,
        "routes": {},
        "quality": {"standardOtherProviders": False},
        "limits": {},
    }
    doc.update(changes)
    return doc


def _apply(tmp_path, doc):
    path = tmp_path / "controller.json"
    path.write_text(json.dumps(doc), encoding="utf-8")
    result = controller.apply_files(str(path))
    assert result["active"] is True
    return result


def test_catalog_has_fixed_names_primary_metadata_and_optional_auth_readiness(monkeypatch):
    monkeypatch.delenv("ADARSH_QWEN27_API_KEY", raising=False)
    monkeypatch.delenv("ADARSH_QWEN35_API_KEY", raising=False)
    result = main_models.catalog()
    rows = {row["id"]: row for row in result["models"]}

    assert rows["own-qwen27"] == {
        "id": "own-qwen27", "name": "Qwen 3.8 27B", "provider": "qwen27",
        "model": "qwen3.8:27b-ud-q5-xl", "ready": True, "primary": True, "reason": "",
    }
    assert rows["own-qwen35"]["name"] == "Qwen 3.6 35B"
    assert rows["own-qwen35"]["primary"] is True
    assert rows["gpt-oss-120b"]["primary"] is False
    assert "ADARSH_QWEN27_API_KEY" not in repr(result)


def test_controller_legacy_authority_coexists_without_rewriting_owned_qwen(tmp_path):
    doc = _document(
        routes={},
        quality={"standardOtherProviders": False},
    )
    _apply(tmp_path, doc)

    assert config.REGISTRY["own-qwen27"].provider == "qwen27"
    assert config.REGISTRY["own-qwen27"].model == "qwen3.8:27b-ud-q5-xl"
    assert config.REGISTRY["own-qwen35"].provider == "qwen35"
    assert config.REGISTRY["own-qwen35"].model == "qwen3.6:35b-a3b"
    assert config.PROVIDERS["qwen27"].base_url == "https://adarsh-qwen38-ram37.loca.lt/v1"
    assert config.PROVIDERS["qwen35"].base_url == "https://blue-walls-think.loca.lt/v1"
    assert config.STANDARD_CHAIN_LABELS == ("own-qwen27",)
    assert config.STANDARD_OTHER_PROVIDERS is True
    assert config.STANDARD_NO_FALLBACK is True


def test_controller_cannot_rewrite_app_owned_qwen_identities(tmp_path):
    for label, provider, model in (
        ("own-qwen27", "groq", "qwen3.8:27b-ud-q5-xl"),
        ("own-qwen35", "qwen35", "different-model"),
    ):
        doc = _document(models=[
            *_document()["models"],
            {"label": label, "provider": provider, "model": model, "enabled": True, "extra": {}},
        ])
        with pytest.raises(controller.ControllerConfigError, match="app-owned provider/model is immutable"):
            controller.validate_document(doc)


def test_legacy_controller_routes_apply_without_redirecting_fixed_qwen_defaults(tmp_path):
    doc = _document(routes={"utility:quick": ["gpt-oss-120b", "gemini-3.8-flash", "nemotron-ultra"]})
    _apply(tmp_path, doc)
    assert [item.label for item in config.chain_of(config.QUICK)] == doc["routes"]["utility:quick"]
    assert config.STANDARD_CHAIN_LABELS == ("own-qwen27",)
    assert config.REGISTRY["own-qwen27"].provider == "qwen27"
    assert config.REGISTRY["own-qwen27"].model == "qwen3.8:27b-ud-q5-xl"


def test_controller_does_not_use_owned_qwen_as_legacy_route_repair(tmp_path):
    doc = _document(
        routes={"utility:quick": ["gpt-oss-120b", "gemini-3.8-flash", "nemotron-ultra"]},
    )
    _apply(tmp_path, doc)
    assert config.QUICK.label == "gpt-oss-120b"
    assert config.STANDARD_CHAIN_LABELS == ("own-qwen27",)


def test_qwen_request_is_exact_non_streaming_bypasses_tunnel_and_omits_blank_auth(monkeypatch):
    monkeypatch.delenv("ADARSH_QWEN27_API_KEY", raising=False)
    spec = config.REGISTRY["own-qwen27"]
    seen = {}

    def handler(request):
        seen["url"] = str(request.url)
        seen["headers"] = dict(request.headers)
        seen["body"] = json.loads(request.content)
        return httpx.Response(200, json={"choices": [{"message": {"content": "ok"}, "finish_reason": "stop"}],
                                       "usage": {"total_tokens": 3}})

    async def call():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler), follow_redirects=True) as client:
            return await llm._try_model(client, spec, [{"role": "user", "content": "hello"}],
                                        None, 32, 5, 0, strict_options=True)

    assert run(call()) == "ok"
    assert seen["url"] == "https://adarsh-qwen38-ram37.loca.lt/v1/chat/completions"
    assert seen["body"]["model"] == "qwen3.8:27b-ud-q5-xl"
    assert seen["body"]["stream"] is False
    assert seen["headers"]["bypass-tunnel-reminder"] == "1"
    assert "authorization" not in seen["headers"]


def test_qwen_request_uses_only_its_key_and_keeps_private_context(monkeypatch):
    monkeypatch.setenv("ADARSH_QWEN35_API_KEY", "qwen-local-secret")
    spec = config.REGISTRY["own-qwen35"]
    seen = {}

    def handler(request):
        seen["headers"] = dict(request.headers)
        seen["body"] = json.loads(request.content)
        return httpx.Response(200, json={"choices": [{"message": {"content": "ok"}, "finish_reason": "stop"}]})

    async def call():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler), follow_redirects=False) as client:
            messages = [{"role": "user", "content": "<ADARSH_PRIVATE_CONTEXT>private note</ADARSH_PRIVATE_CONTEXT> question"}]
            return await llm._try_model(client, spec, messages, None, 32, 5, 0, strict_options=True)

    assert run(call()) == "ok"
    assert seen["headers"]["authorization"] == "Bearer qwen-local-secret"
    assert "private note" in seen["body"]["messages"][0]["content"]
    assert "qwen-local-secret" not in repr(seen["body"])


def test_strict_single_selected_qwen_has_no_cross_model_fallback(monkeypatch):
    monkeypatch.delenv("ADARSH_QWEN27_API_KEY", raising=False)
    calls = []

    async def fake_try(*args, **kwargs):
        calls.append(args[1].label)
        raise llm._Skip("endpoint failed", retry=False)

    monkeypatch.setattr(llm, "_try_model", fake_try)
    with pytest.raises(llm.LLMError, match="no other model was called|selected model could not answer"):
        run(llm.chat_single(
            httpx.AsyncClient(transport=httpx.MockTransport(lambda _r: httpx.Response(500))),
            config.REGISTRY["own-qwen27"],
            [{"role": "user", "content": "hello"}],
            max_tokens=16,
        ))
    assert calls == ["own-qwen27"]


def test_implicit_owner_default_routes_app_code_before_public_or_personal_context(monkeypatch):
    import chat_adapter
    import source_review
    seen = []

    async def answer(query, spec, lang):
        seen.append((query, spec.label))
        return {"type": "text", "text": "Grounded code explanation", "sources": []}

    async def forbidden(*args, **kwargs):
        raise AssertionError("app-source queries must not reach normal chat or public retrieval")

    monkeypatch.setattr(source_review, "answer_question", answer)
    monkeypatch.setattr(chat_adapter.sources, "gather", forbidden)
    monkeypatch.setattr(chat_adapter, "_quick_reply", forbidden)
    out = run(chat_adapter.handle({"text": "Review Adarsh app code for bugs", "mode": "standard"}))
    assert out[0]["text"] == "Grounded code explanation"
    assert seen == [("Review Adarsh app code for bugs", "own-qwen27")]


def test_implicit_owner_default_greeting_keeps_qwen_default_selection(monkeypatch):
    import chat_adapter
    seen = []

    async def answer(*args, **kwargs):
        seen.append((kwargs.get("model_label"), config.STANDARD_CHAIN_LABELS))
        return {"text": "Hello from Qwen", "used": "own-qwen27", "searches": 0,
                "wiki": [], "sources": [], "secs": 0.1}

    async def forbidden(*args, **kwargs):
        raise AssertionError("a primary greeting must not reach legacy council")

    monkeypatch.setattr(chat_adapter.standard_agent, "answer", answer)
    monkeypatch.setattr(chat_adapter.pipeline, "run", forbidden)
    out = run(chat_adapter.handle({"text": "hello", "mode": "standard", "research": False}))
    assert out[0]["text"] == "Hello from Qwen"
    assert seen == [(None, ("own-qwen27",))]


def test_native_readiness_supports_optional_auth_qwens_without_secret_values():
    import android_entry
    result = json.loads(android_entry.status())
    assert result["providers"]["qwen27"] is True
    assert result["providers"]["qwen35"] is True
    assert result["keys"]["qwen27"] == [1]
    assert "ADARSH_QWEN27_API_KEY" not in json.dumps(result)


def test_android_bridge_catalog_and_owner_chat_do_not_require_a_legacy_api_key(monkeypatch):
    import android_entry
    for name in android_entry.KEY_NAMES:
        monkeypatch.delenv(name, raising=False)
    rows = json.loads(android_entry.handle(json.dumps({"main_models": {"op": "catalog"}})))["models"]
    assert [row["id"] for row in rows if row["primary"]] == ["own-qwen27", "own-qwen35"]
    seen = []
    async def no_network(body, cb):
        seen.append(body["main_model"])
        return {"type": "text", "text": "mock endpoint accepted"}
    monkeypatch.setattr(android_entry, "_run", no_network)
    for alias in config.OWN_QWEN_LABELS:
        out = json.loads(android_entry.handle(json.dumps({"mode": "standard", "main_model": alias, "text": "Gravity samjhao"})))
        assert out["text"] == "mock endpoint accepted"
    assert seen == list(config.OWN_QWEN_LABELS)
