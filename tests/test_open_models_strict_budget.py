import asyncio

import pytest

import config
import health
import llm
import open_models


@pytest.fixture(autouse=True)
def clean(monkeypatch):
    for name in config.SECRET_ENVS:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("GROQ_API_KEY", "strict-test-key")
    health.reset(clear_usage=True)
    health.set_stage("open_models")
    yield
    health.reset(clear_usage=True)
    health.set_stage("")


class Reply:
    status_code = 200
    headers = {}
    text = ""

    def __init__(self, text, finish="stop"):
        self.content, self.finish = text, finish

    def json(self):
        return {"choices": [{"message": {"content": self.content}, "finish_reason": self.finish}],
                "usage": {"total_tokens": 12}}


class Client:
    def __init__(self, reply):
        self.reply, self.payloads = reply, []

    async def post(self, url, json, **kwargs):
        self.payloads.append(json)
        return self.reply


def test_strict_does_not_inflate_thinking_or_silently_complete_length_limited_reply(monkeypatch):
    monkeypatch.setattr(llm.thinking, "plan", lambda *a: pytest.fail("no automatic thinking inflation"))
    client = Client(Reply("Partial answer", "length"))
    spec = config.use("gpt-oss-120b", "open_models", ())
    answer = asyncio.run(llm.chat_single(client, spec, [{"role": "user", "content": "q"}],
                                        max_tokens=64, retries=0))
    assert len(client.payloads) == 1
    assert not {"max_tokens", "max_completion_tokens", "max_output_tokens"} & client.payloads[0].keys()
    assert answer.endswith("[Incomplete: provider/model output limit reached.]")


def test_strict_empty_thinking_result_never_retries_with_larger_token_budget(monkeypatch):
    monkeypatch.setattr(llm, "_think_retry", lambda *a: pytest.fail("must not increase selected output budget"))
    client = Client(Reply("", "length"))
    spec = config.use("gpt-oss-120b", "open_models", ())
    with pytest.raises(llm.LLMError):
        asyncio.run(llm.chat_single(client, spec, [{"role": "user", "content": "q"}],
                                   max_tokens=64, retries=0))
    assert len(client.payloads) == 1
    assert not {"max_tokens", "max_completion_tokens", "max_output_tokens"} & client.payloads[0].keys()


def test_strict_outer_deadline_cancels_provider_await(monkeypatch):
    async def scenario():
        cleaned = asyncio.Event()

        async def slow(*args, **kwargs):
            try:
                await asyncio.Event().wait()
            finally:
                cleaned.set()

        monkeypatch.setattr(llm, "_try_model", slow)
        spec = config.use("gpt-oss-120b", "open_models", ())
        with pytest.raises(llm.LLMError, match="timed out"):
            await llm.chat_single(None, spec, [{"role": "user", "content": "q"}], budget=0.01)
        assert cleaned.is_set()

    asyncio.run(scenario())


def test_huge_numeric_option_is_a_clear_validation_error():
    with pytest.raises(open_models.OpenModelsError, match="finite"):
        open_models._options({"backend": "api", "model": "gpt-oss-120b", "temperature": 10**500})


def test_client_context_budget_never_truncates_the_current_question():
    body = {"text": "x" * 6000, "open_models": {"backend": "api", "model": "gpt-oss-120b",
            "context": 512, "max_tokens": 64}}
    with pytest.raises(open_models.OpenModelsError, match="model context"):
        open_models._validate_chat(body)
    assert len(body["text"]) == 6000
