"""The stand-alone OpenAI-compatible service, tested over real loopback sockets with the fake search/reader."""
import asyncio
import json

import pytest

from research_engine.config import ResearchConfig
from research_engine.engine import ResearchEngine
from research_engine.memory import ResearchMemory
from research_engine.service import ResearchService, extract_question, serve
from research_engine.tests.helpers import run
from research_engine.tests.test_re_engine import FakeHub, FakeReader, Q


def svc(key="", **kw):
    eng = ResearchEngine(ResearchConfig(enable_youtube=False), hub=kw.pop("hub", FakeHub()), reader=FakeReader(), memory=ResearchMemory(""))
    return ResearchService(eng, key=key, **kw)


async def req(service, method, path, body=None, headers=None, raw_body=None):
    server = await asyncio.start_server(service.handle, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    try:
        r, w = await asyncio.open_connection("127.0.0.1", port)
        data = raw_body if raw_body is not None else (json.dumps(body).encode() if body is not None else b"")
        h = {"Host": "x", "Content-Length": str(len(data)), **(headers or {})}
        w.write(f"{method} {path} HTTP/1.1\r\n".encode() + "".join(f"{k}: {v}\r\n" for k, v in h.items()).encode() + b"\r\n" + data)
        await w.drain()
        resp = await asyncio.wait_for(r.read(), 30)
        w.close()
    finally:
        server.close()
    head, _, payload = resp.partition(b"\r\n\r\n")
    return int(head.split(b" ")[1]), head.decode(), payload


def test_extract_question_strips_adarsh_history_block_and_handles_parts():
    msg = "What is X?\n\n[Earlier in this chat, context only]\nUser: hi\nAssistant: hello"
    assert extract_question({"messages": [{"role": "system", "content": "s"}, {"role": "user", "content": msg}]}) == "What is X?"
    assert extract_question({"messages": [{"role": "user", "content": [{"type": "text", "text": "A"}, {"type": "image_url"}, {"type": "text", "text": "B"}]}]}) == "A B"
    assert extract_question({}) == "" and extract_question({"messages": "x"}) == ""


def test_models_endpoint_matches_adarsh_contract():
    code, _, body = run(req(svc(), "GET", "/v1/models"))
    ids = [m["id"] for m in json.loads(body)["data"]]
    import re
    assert code == 200 and "adarsh-research-standard" in ids
    assert all(re.fullmatch(r"^[A-Za-z0-9@][A-Za-z0-9._:/@+-]{0,199}$", i) for i in ids)     # ADARSH's SERVER_MODEL_ID_RE


def test_chat_completion_returns_cited_report_in_openai_shape():
    msg = Q + "\n\n[Earlier in this chat, context only]\nUser: unrelated"
    code, head, body = run(req(svc(), "POST", "/v1/chat/completions",
                               {"model": "adarsh-research-quick", "messages": [{"role": "user", "content": msg}], "temperature": 0.2}))
    d = json.loads(body)
    assert code == 200 and "application/json" in head and d["choices"][0]["message"]["role"] == "assistant"
    assert d["choices"][0]["message"]["content"].startswith("# Research report") and "Sources" in d["choices"][0]["message"]["content"]
    assert d["choices"][0]["finish_reason"] == "stop" and "unrelated" not in d["choices"][0]["message"]["content"].split("Sources")[0][:200]


def test_streaming_variant_and_missing_model_default():
    code, head, body = run(req(svc(), "POST", "/v1/chat/completions", {"stream": True, "messages": [{"role": "user", "content": Q}]}))
    assert code == 200 and "text/event-stream" in head and body.rstrip().endswith(b"data: [DONE]")
    first = json.loads(body.split(b"\n\n")[0][6:])
    assert first["choices"][0]["delta"]["content"].startswith("# Research report")


def test_auth_limits_and_errors():
    s = svc(key="secret")
    assert run(req(s, "GET", "/v1/models"))[0] == 401
    assert run(req(s, "GET", "/v1/models", headers={"Authorization": "Bearer nope"}))[0] == 401
    assert run(req(s, "GET", "/v1/models", headers={"Authorization": "Bearer secret"}))[0] == 200
    s = svc()
    assert run(req(s, "GET", "/nothing"))[0] == 404
    assert run(req(s, "POST", "/v1/chat/completions", raw_body=b"{bad"))[0] == 400
    assert run(req(s, "POST", "/v1/chat/completions", {"messages": []}))[0] == 400
    assert run(req(s, "POST", "/v1/chat/completions", headers={"Content-Length": "999999999"}, raw_body=b"x"))[0] == 413
    assert run(req(s, "POST", "/v1/chat/completions", headers={"Transfer-Encoding": "chunked"}, raw_body=b""))[0] == 411
    assert run(req(s, "GET", "/v1/chat/completions"))[0] == 405


def test_timeout_and_concurrency_limit():
    class Slow(FakeHub):
        async def search(self, *a, **k):
            await asyncio.sleep(5)
            return [], []
    s = svc(hub=Slow(), budget_s=0.3)
    assert run(req(s, "POST", "/v1/chat/completions", {"messages": [{"role": "user", "content": Q}]}))[0] == 504
    assert s._active == 0                                                       # slot released after a timeout

    async def two():
        s2 = svc(hub=Slow(), budget_s=1.5)
        body = {"messages": [{"role": "user", "content": Q}]}
        a = asyncio.create_task(req(s2, "POST", "/v1/chat/completions", body))
        await asyncio.sleep(0.2)
        b = await req(s2, "POST", "/v1/chat/completions", body)
        await a
        return b[0]
    assert run(two()) == 429


def test_refuses_public_bind_without_key():
    with pytest.raises(SystemExit):
        run(serve("0.0.0.0", 0, svc()))
