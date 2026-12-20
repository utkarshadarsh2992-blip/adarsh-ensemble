"""Stand-alone Research Engine service that speaks the OpenAI-compatible protocol ADARSH already supports for its
"Open Models" self-hosted server. It lets ADARSH use the engine with ZERO changes to any ADARSH file.

    python -m research_engine.service            # listens on http://127.0.0.1:8765/v1 (loopback only by default)

In ADARSH, set the self-hosted server URL to  http://127.0.0.1:8765/v1  (or your HTTPS URL), then pick a model such as
`adarsh-research-standard`. Each chat message becomes one research run; the reply is the cited Markdown report.

Pure standard library (runs under Termux / a plain Python install). Security: loopback bind by default; a non-loopback bind is
refused unless RESEARCH_SERVICE_KEY is set; Bearer key compared in constant time; request size/time limits; at most
RESEARCH_SERVICE_MAX_JOBS concurrent runs. Environment:
  RESEARCH_SERVICE_HOST (127.0.0.1)  RESEARCH_SERVICE_PORT (8765)  RESEARCH_SERVICE_KEY (none)
  RESEARCH_SERVICE_BUDGET_S (240: hard cap per answer; ADARSH's Standard budget is 300 s)  RESEARCH_SERVICE_MAX_JOBS (1)
plus the usual RESEARCH_ENGINE_* settings (database path, contact email, ...). RESEARCH_ENGINE=1 is NOT needed here: that flag only
gates hooks inside ADARSH; starting this service is itself the explicit opt-in.
"""
from __future__ import annotations

import asyncio
import hmac
import json
import os
import re
import sys
import time
import uuid

from .config import ResearchConfig
from .engine import ResearchEngine
from .log import get_logger

log = get_logger("service")
MODELS = {f"adarsh-research-{d}": d for d in ("quick", "standard", "deep", "academic")}
MAX_HEADER, MAX_BODY = 16_384, 262_144
_CONTEXT = re.compile(r"\n\n\[Earlier in this chat, context only\].*\Z", re.S)
LOOPBACK = {"127.0.0.1", "localhost", "::1"}


def extract_question(payload: dict) -> str:
    """Last user message; ADARSH appends an '[Earlier in this chat, context only]' block, which is not part of the question."""
    msgs = payload.get("messages")
    if not isinstance(msgs, list):
        return ""
    for m in reversed(msgs):
        if isinstance(m, dict) and m.get("role") == "user":
            c = m.get("content")
            if isinstance(c, list):
                c = " ".join(p.get("text", "") for p in c if isinstance(p, dict) and p.get("type") == "text")
            if isinstance(c, str):
                return " ".join(_CONTEXT.sub("", c).split())
    return ""


def _chat_body(model: str, content: str, finish: str = "stop") -> dict:
    return {"id": "chatcmpl-" + uuid.uuid4().hex[:24], "object": "chat.completion", "created": int(time.time()), "model": model,
            "choices": [{"index": 0, "message": {"role": "assistant", "content": content}, "finish_reason": finish}],
            "usage": {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}}


def _sse(model: str, content: str) -> bytes:
    cid, now = "chatcmpl-" + uuid.uuid4().hex[:24], int(time.time())
    first = {"id": cid, "object": "chat.completion.chunk", "created": now, "model": model,
             "choices": [{"index": 0, "delta": {"role": "assistant", "content": content}, "finish_reason": None}]}
    last = {"id": cid, "object": "chat.completion.chunk", "created": now, "model": model,
            "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]}
    return f"data: {json.dumps(first)}\n\ndata: {json.dumps(last)}\n\ndata: [DONE]\n\n".encode()


class ResearchService:
    def __init__(self, engine: ResearchEngine | None = None, key: str = "", budget_s: float = 240.0, max_jobs: int = 1):
        self.engine = engine or ResearchEngine(ResearchConfig.from_env())
        self.key, self.budget_s, self.max_jobs = key, budget_s, max_jobs
        self._active = 0

    # ------------------------------------------------------------------ http plumbing
    @staticmethod
    def _resp(status: int, body: bytes, ctype: str = "application/json", extra: str = "") -> bytes:
        reason = {200: "OK", 400: "Bad Request", 401: "Unauthorized", 404: "Not Found", 405: "Method Not Allowed",
                  411: "Length Required", 413: "Payload Too Large", 429: "Too Many Requests", 500: "Internal Server Error",
                  504: "Gateway Timeout"}.get(status, "Error")
        head = (f"HTTP/1.1 {status} {reason}\r\nContent-Type: {ctype}\r\nContent-Length: {len(body)}\r\n"
                f"Cache-Control: no-store\r\nConnection: close\r\n{extra}\r\n")
        return head.encode() + body

    def _json(self, status, obj) -> bytes:
        return self._resp(status, json.dumps(obj, ensure_ascii=False).encode())

    def _err(self, status, message, code) -> bytes:
        return self._json(status, {"error": {"message": message, "type": "invalid_request_error", "code": code}})

    def _authorized(self, headers: dict) -> bool:
        if not self.key:
            return True
        got = headers.get("authorization", "")
        got = got[7:].strip() if got.lower().startswith("bearer ") else ""
        return hmac.compare_digest(got.encode(), self.key.encode())

    async def handle(self, reader, writer):
        try:
            try:
                raw = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), 15)
            except (asyncio.IncompleteReadError, asyncio.LimitOverrunError, asyncio.TimeoutError):
                return
            if len(raw) > MAX_HEADER:
                writer.write(self._err(400, "headers too large", "bad_request"))
                return
            lines = raw.decode("latin-1").split("\r\n")
            try:
                method, target, _ = lines[0].split(" ", 2)
            except ValueError:
                writer.write(self._err(400, "bad request line", "bad_request"))
                return
            headers = {}
            for ln in lines[1:]:
                if ":" in ln:
                    k, v = ln.split(":", 1)
                    headers[k.strip().lower()] = v.strip()
            path = target.split("?", 1)[0].rstrip("/")
            if not self._authorized(headers):
                writer.write(self._err(401, "invalid or missing API key", "invalid_api_key"))
                return
            if path in ("/v1/models", "/models") and method == "GET":
                writer.write(self._json(200, {"object": "list", "data": [
                    {"id": m, "object": "model", "created": 0, "owned_by": "adarsh-research-engine"} for m in MODELS]}))
                return
            if path in ("/v1/chat/completions", "/chat/completions"):
                if method != "POST":
                    writer.write(self._err(405, "use POST", "method_not_allowed"))
                    return
                if "transfer-encoding" in headers:
                    writer.write(self._err(411, "chunked request bodies are not supported", "length_required"))
                    return
                try:
                    n = int(headers.get("content-length", ""))
                except ValueError:
                    writer.write(self._err(411, "Content-Length required", "length_required"))
                    return
                if not 0 <= n <= MAX_BODY:
                    writer.write(self._err(413, "request too large", "request_too_large"))
                    return
                try:
                    body = await asyncio.wait_for(reader.readexactly(n), 15)
                    payload = json.loads(body)
                except (asyncio.IncompleteReadError, asyncio.TimeoutError, ValueError):
                    writer.write(self._err(400, "invalid JSON body", "bad_request"))
                    return
                writer.write(await self._chat(payload if isinstance(payload, dict) else {}))
                return
            writer.write(self._err(404, "not found", "not_found"))
        except Exception as exc:                                    # never let one request kill the server
            log.error("request error: %s", type(exc).__name__)
            try:
                writer.write(self._err(500, "internal error", "server_error"))
            except Exception:
                pass
        finally:
            try:
                await writer.drain()
            except Exception:
                pass
            writer.close()

    async def _chat(self, payload: dict) -> bytes:
        model = payload.get("model") if isinstance(payload.get("model"), str) else "adarsh-research-standard"
        depth = MODELS.get(model, "standard")                      # ADARSH may omit the model: default to standard
        question = extract_question(payload)
        if len(question) < 3:
            return self._err(400, "no user question found", "invalid_messages")
        if self._active >= self.max_jobs:
            return self._err(429, "a research run is already in progress; try again shortly", "rate_limit")
        self._active += 1
        try:
            rep = await asyncio.wait_for(self.engine.run(question, depth), self.budget_s)
            content = rep.markdown
        except asyncio.TimeoutError:
            return self._err(504, f"research exceeded the {self.budget_s:g}s limit; try the 'quick' model", "timeout")
        except ValueError as exc:
            return self._err(400, str(exc), "invalid_request")
        finally:
            self._active -= 1
        if payload.get("stream") is True:
            return self._resp(200, _sse(model, content), "text/event-stream")
        return self._json(200, _chat_body(model, content))


async def serve(host: str, port: int, svc: ResearchService):
    if host.lower() not in LOOPBACK and not svc.key:
        raise SystemExit("refusing to listen on a non-loopback address without RESEARCH_SERVICE_KEY")
    server = await asyncio.start_server(svc.handle, host, port, limit=MAX_HEADER)
    shown = server.sockets[0].getsockname()
    print(f"Research Engine service ready: http://{shown[0]}:{shown[1]}/v1   models: {', '.join(MODELS)}", file=sys.stderr)
    async with server:
        await server.serve_forever()


def main() -> int:
    host = os.getenv("RESEARCH_SERVICE_HOST", "127.0.0.1")
    port = int(os.getenv("RESEARCH_SERVICE_PORT", "8765"))
    svc = ResearchService(key=os.getenv("RESEARCH_SERVICE_KEY", ""), budget_s=float(os.getenv("RESEARCH_SERVICE_BUDGET_S", "240")),
                          max_jobs=max(1, int(os.getenv("RESEARCH_SERVICE_MAX_JOBS", "1"))))
    try:
        asyncio.run(serve(host, port, svc))
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
