"""Async client for OpenAI-compatible chat endpoints, with fail-over chains.

chat(client, spec, messages) tries the primary provider's models and keys before another provider,
preserving each provider's model order from spec.fallbacks. A candidate is SKIPPED when its key is missing, it is cooling
down after a 429/error, its local daily quota is used up, or the prompt estimate would not fit its
tokens-per-minute limit. Before every call it reserves a slot in our own per-minute window
(health.reserve_slot), so parallel requests are spaced out instead of fired together and 429s become rare.
A real 429 is read properly (Retry-After, the provider's "retry in 34s", per-minute vs per-DAY).
Every outcome feeds health.py so later calls skip bad models faster.
Several API keys per provider (config.KEY_SLOTS): each model of the chain is tried with key 1, then key 2, then key 3
(only the configured ones) before the chain moves to the next model. A key that hits its limit (429), needs credits
(402), is rejected (401/403) or meets a server error (5xx / network) hands over to the next key at once.
Thinking models may stop at their own/provider output boundary. When one returns an empty length-stopped answer, the
same model/key can be retried once with lighter reasoning. Historical max_tokens arguments are compatibility hints
for the reasoning/quota planner only: no output-token field is sent to providers, and TPM preflight reserves the
known prompt only. Completion usage is accounted from the provider response.
Network: slow providers (config.STREAM_PROVIDERS) are asked with stream=true so the connection never sits silent while
the model is queued or thinking (some phone networks drop silent connections: httpx ReadError); _post_stream turns the
events back into one normal response. make_client() adds TCP keep-alive probes for the same reason.
"""
import asyncio
from dataclasses import replace
import json
import re
import socket
import time
import uuid
import weakref

import httpx

import config
import health
import thinking
from config import PROVIDERS, ModelSpec

_THINK_RE = re.compile(r"<think>.*?</think>", re.DOTALL)
_OPEN_THINK_RE = re.compile(r"<think>.*$", re.DOTALL)

# Content writers may wait for a provider to queue and finish indefinitely, but
# connection establishment, upload, and pool acquisition remain bounded.  This
# is intentionally local to the opt-in chat_single path; ordinary model calls
# still use their configured response timeout.
_CONTENT_CONNECT_TIMEOUT_S = 15.0
_CONTENT_WRITE_TIMEOUT_S = 60.0
_CONTENT_POOL_TIMEOUT_S = 30.0
_CONTENT_RECIPROCAL_FALLBACKS = {
    "kimi-k3.1-pro": "gemini-3.8-flash",
    "gemini-3.8-flash": "kimi-k3.1-pro",
}
_CONTENT_IDENTITIES = {
    "kimi-k3.1-pro": ("nvidia", "moonshotai/kimi-k3.1-pro"),
    "gemini-3.8-flash": ("gemini", "gemini-3.8-flash"),
}


def _content_transport_timeout() -> httpx.Timeout:
    return httpx.Timeout(
        None,
        connect=_CONTENT_CONNECT_TIMEOUT_S,
        write=_CONTENT_WRITE_TIMEOUT_S,
        pool=_CONTENT_POOL_TIMEOUT_S,
    )

_CONCURRENCY = {"openrouter": 4, "groq": 4, "gemini": 6, "cloudflare": 3, "nvidia": 3,
                "qwen27": 2, "qwen35": 2}  # parallel requests per provider
_sems: weakref.WeakKeyDictionary = weakref.WeakKeyDictionary()


class LLMError(Exception):
    pass


class KeySlotsExhausted(LLMError):
    """All explicitly known key slots for one selected model were unavailable.

    This is deliberately structured so content fallback never has to inspect a provider
    error string.  Ordinary callers continue to receive the existing ``LLMError`` shape.
    """
    def __init__(self, label: str, reasons: dict[str, str], *, fallbackable: bool = True):
        self.label = label
        self.reasons = dict(reasons)
        self.fallbackable = bool(fallbackable)
        super().__init__(f"{label}: selected model key slots exhausted: {self.reasons}")


class _Skip(Exception):
    """This candidate cannot serve the request: try the next model in the chain.
    retry=False: waiting will not fix it (empty answer, bad request, too big, daily quota...), so this call
                 does not come back to it in the second round.
    retry_in:    seconds after which it may work again (rate limit); lets chat() decide to wait for it.
    whole_model: the failure belongs to the MODEL, not to this key (its other keys would fail the same way).
    boost:       legacy reasoning-planner state for the model's NEXT key; no output limit is put on the wire."""
    def __init__(self, reason: str, retry: bool = True, retry_in: float | None = None, whole_model: bool = False,
                 boost: tuple | None = None, fallbackable: bool = True):
        super().__init__(reason)
        self.retry = retry
        self.retry_in = retry_in
        self.whole_model = whole_model
        self.boost = boost
        self.fallbackable = fallbackable


def _sem(provider: str) -> asyncio.Semaphore:
    loop = asyncio.get_running_loop()
    per_loop = _sems.get(loop)
    if per_loop is None:
        per_loop = {}
        _sems[loop] = per_loop
    if provider not in per_loop:
        per_loop[provider] = asyncio.Semaphore(_CONCURRENCY.get(provider, 4))
    return per_loop[provider]


_PRIVATE_OPEN = "<ADARSH_PRIVATE_CONTEXT>"
_PRIVATE_CLOSE = "</ADARSH_PRIVATE_CONTEXT>"


def _messages_for_provider(messages: list[dict], provider: str) -> list[dict]:
    """Remove locally marked personal context before a non-approved provider call.

    The current question and untrusted task material remain intact. This is deliberately
    recomputed for every fallback candidate rather than once for the whole chain.
    """
    if provider in config.PERSONAL_CONTEXT_PROVIDERS:
        return messages
    out = []
    for msg in messages:
        item = dict(msg)
        content = item.get("content")
        if isinstance(content, str):
            content = re.sub(re.escape(_PRIVATE_OPEN) + r".*?" + re.escape(_PRIVATE_CLOSE), "", content,
                             flags=re.DOTALL)
            item["content"] = content.strip()
        out.append(item)
    return out


_SECRET_PATTERNS = (
    re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._~+/=-]+"),
    re.compile(r"(?i)\b(?:sk-|gsk_|nvapi-|AIza)[A-Za-z0-9._~+/=-]+"),
    re.compile(r"(?i)([?&]key=)[^&\s]+"),
)


def _redact_sensitive(value: object, limit: int = 240) -> str:
    """Return a short provider-boundary error safe for traces, logs, and UI replies."""
    text = str(value or "")
    for env_name in getattr(config, "SECRET_ENVS", ()):
        secret = __import__("os").getenv(env_name, "")
        if secret:
            text = text.replace(secret, "***")
    for pattern in _SECRET_PATTERNS:
        text = pattern.sub(lambda m: (m.group(1) if m.lastindex else "") + "***", text)
    return re.sub(r"\s+", " ", text).strip()[:limit]


def _keepalive_options() -> list[tuple[int, int, int]]:
    """TCP keep-alive socket options (only those this OS accepts). A probe every few silent seconds keeps the phone's /
    carrier's NAT entry for the connection alive while a model is still queued or thinking."""
    idle = config.TCP_KEEPALIVE_S
    if idle <= 0 or not hasattr(socket, "SO_KEEPALIVE"):
        return []
    wanted = [(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)]
    for name, value in (("TCP_KEEPIDLE", idle), ("TCP_KEEPINTVL", max(5, idle // 2)), ("TCP_KEEPCNT", 6)):
        if hasattr(socket, name):
            wanted.append((socket.IPPROTO_TCP, getattr(socket, name), value))
    if not hasattr(socket, "TCP_KEEPIDLE") and hasattr(socket, "TCP_KEEPALIVE"):  # macOS name of the idle time
        wanted.append((socket.IPPROTO_TCP, socket.TCP_KEEPALIVE, idle))
    ok = []
    try:  # an option the OS refuses would make EVERY connect fail inside httpx: test each one first
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
            for opt in wanted:
                try:
                    probe.setsockopt(*opt)
                    ok.append(opt)
                except OSError:
                    pass
    except OSError:
        return []
    return ok


def make_client(**kwargs) -> httpx.AsyncClient:
    """HTTP client for model calls: TCP keep-alive on every connection, and one quick retry when the CONNECT fails
    (httpx never re-sends a request that already went out). Same defaults as httpx.AsyncClient() otherwise."""
    transport = httpx.AsyncHTTPTransport(socket_options=_keepalive_options() or None, retries=1)
    # Fixed localtunnel providers must never follow a redirect: a redirect can
    # move an Authorization-bearing request to an unintended host.
    kwargs.setdefault("follow_redirects", False)
    return httpx.AsyncClient(transport=transport, **kwargs)


_NOT_COPIED = {"content-encoding", "content-length", "transfer-encoding", "content-type"}


async def _post_stream(client, url: str, payload: dict, headers: dict, timeout,
                       include_reasoning: bool = False):
    """POST with stream=true, then hand back ONE normal response, as if stream had been false.

    The answer text is the joined content deltas. When explicitly requested, provider-emitted reasoning fields are
    collected separately; content is never inferred to be reasoning.
    finish_reason, usage and an error event are kept. A non-200 or a server that ignored stream=true and sent JSON
    is returned as it came. A stream that just stops (no finish_reason, no [DONE]) is a broken connection, not a
    short answer: it raises like any other network error. Ordinary calls retain their read-gap and elapsed
    deadlines; the opt-in content timeout has ``read=None`` and therefore keeps only connect/write/pool limits."""
    read_timeout = timeout.read if isinstance(timeout, httpx.Timeout) else timeout
    deadline = None if read_timeout is None else time.monotonic() + max(2 * read_timeout, 60.0)
    async with client.stream("POST", url, json={**payload, "stream": True}, headers=headers, timeout=timeout) as r:
        if r.status_code != 200 or "text/event-stream" not in r.headers.get("content-type", ""):
            await r.aread()
            return r
        parts, reasoning_parts, finish, usage, err, done = [], [], None, None, None, False
        async for line in r.aiter_lines():
            if deadline is not None and time.monotonic() > deadline:
                raise httpx.ReadTimeout("answer still streaming at the deadline")
            if not line.startswith("data:"):
                continue  # blank separators and ": keep-alive" comments
            chunk = line[5:].strip()
            if chunk == "[DONE]":
                done = True
                break
            try:
                event = json.loads(chunk)
            except ValueError:
                continue
            if not isinstance(event, dict):
                continue
            if event.get("error"):
                err = event["error"]
            if isinstance(event.get("usage"), dict):
                usage = event["usage"]
            for choice in event.get("choices") or []:
                if not isinstance(choice, dict):
                    continue
                delta = choice.get("delta") or choice.get("message") or {}
                piece = delta.get("content") if isinstance(delta, dict) else None
                if isinstance(piece, str):
                    parts.append(piece)
                if include_reasoning and isinstance(delta, dict):
                    reason = delta.get("reasoning_content")
                    if not isinstance(reason, str):
                        reason = delta.get("reasoning")
                    if isinstance(reason, str):
                        reasoning_parts.append(reason)
                if choice.get("finish_reason"):
                    finish = choice["finish_reason"]
        kept = [(k, v) for k, v in r.headers.items() if k.lower() not in _NOT_COPIED]
    if err is not None and (finish in (None, "error") or not parts):
        body = {"error": err}  # handled like OpenRouter's error-inside-a-200
    elif finish is None and not done:
        raise httpx.RemoteProtocolError("stream ended before the answer was complete")
    else:
        message = {"content": "".join(parts)}
        if include_reasoning and reasoning_parts:
            message["reasoning_content"] = "".join(reasoning_parts)
        body = {"choices": [{"message": message, "finish_reason": finish}], "usage": usage or {}}
    return httpx.Response(200, headers=kept, json=body)


def _est_tokens(messages: list[dict]) -> int:
    # conservative: Hinglish / code / math tokenize worse than plain English
    chars, images = 0, 0
    for message in messages:
        content = message.get("content") or ""
        if isinstance(content, str):
            chars += len(content)
        elif isinstance(content, list):
            for part in content:
                if not isinstance(part, dict):
                    continue
                if part.get("type") == "text":
                    chars += len(str(part.get("text") or ""))
                elif part.get("type") == "image_url":
                    # Groq Qwen vision charges images as image tokens, not as their base64 character count.
                    images += 1
    return chars // 3 + 2048 * images + 8 * len(messages)


def _merge_system(messages: list[dict]) -> list[dict]:
    """Some models reject the system role: fold it into the first user message."""
    sys_txt = "\n".join(m["content"] for m in messages if m["role"] == "system")
    rest = [dict(m) for m in messages if m["role"] != "system"]
    if sys_txt and rest and rest[0]["role"] == "user":
        content = rest[0].get("content")
        if isinstance(content, list):
            rest[0]["content"] = [{"type": "text", "text": sys_txt}, *content]
        else:
            rest[0]["content"] = f"{sys_txt}\n\n{content or ''}"
    return rest or messages


def _json(r):
    try:
        data = r.json()
    except ValueError:
        return None
    if isinstance(data, list) and data and isinstance(data[0], dict):
        return data[0]  # Gemini's OpenAI endpoint wraps its errors in a list: [{"error": {...}}]
    return data


def _error_text(data, r) -> str:
    if isinstance(data, dict):
        err = data.get("error")
        if isinstance(err, dict):
            return _redact_sensitive(err.get("message") or err)
        if err:
            return _redact_sensitive(err)
    return _redact_sensitive(getattr(r, "text", "") or "")


def _full_error(data, r) -> str:
    """A bounded, redacted provider message; never retain a complete error body."""
    if isinstance(data, dict):
        err = data.get("error")
        if isinstance(err, dict):
            return _redact_sensitive(err.get("message") or "")
        if err:
            return _redact_sensitive(err)
    return _redact_sensitive(getattr(r, "text", "") or "")


def _ollama_chat_response(response):
    """Adapt Ollama's /api/chat JSON to the strict OpenAI-shaped response consumed below."""
    try:
        data = response.json()
    except (ValueError, AttributeError):
        return response
    if not isinstance(data, dict) or data.get("error"):
        return response
    message = data.get("message")
    if not isinstance(message, dict):
        return response
    content = message.get("content")
    mapped_message = {"content": content if isinstance(content, str) else ""}
    thinking_text = message.get("thinking")
    if isinstance(thinking_text, str):
        mapped_message["reasoning_content"] = thinking_text
    usage = {}
    counts = []
    for source, target in (("prompt_eval_count", "prompt_tokens"), ("eval_count", "completion_tokens")):
        value = data.get(source)
        if type(value) is int and value >= 0:
            usage[target] = value
            counts.append(value)
    if counts:
        usage["total_tokens"] = sum(counts)
    finish = data.get("done_reason")
    mapped = {"choices": [{"message": mapped_message,
                            "finish_reason": finish if isinstance(finish, str) else None}],
              "usage": usage}
    return httpx.Response(200, json=mapped)


def _parse_wait(text: str) -> float | None:
    """"Please try again in 7.2s" / "retry in 34.019s" / "try again in 2m4.8s" / "in 650ms" -> seconds."""
    m = re.search(r"(?:retry|try again)\s+(?:after|in)\s+((?:\d+(?:\.\d+)?\s*(?:ms|h|m|s)\s*)+)", text or "", re.I)
    if not m:
        return None
    total = 0.0
    for num, unit in re.findall(r"(\d+(?:\.\d+)?)\s*(ms|h|m|s)", m.group(1), re.I):
        total += float(num) * {"ms": 0.001, "s": 1.0, "m": 60.0, "h": 3600.0}[unit.lower()]
    return total or None


_DAILY_WORDS = ("per day", "perday", "per-day", "daily", "rpd", "tpd")


def _rate_info(r, data) -> tuple[float | None, bool]:
    """(seconds to wait or None, is it the per-DAY quota?) read from a 429."""
    wait = _retry_after(r)
    if not wait and isinstance(data, dict):
        err = data.get("error")
        for d in (err.get("details") or []) if isinstance(err, dict) else []:  # Gemini: RetryInfo.retryDelay = "34s"
            if isinstance(d, dict) and d.get("retryDelay"):
                wait = _parse_wait("retry in " + str(d["retryDelay"]))
                if wait:
                    break
    if not wait:
        wait = _parse_wait(_full_error(data, r))
    blob = (str(data) + " " + (getattr(r, "text", "") or "")).lower()
    return wait, any(w in blob for w in _DAILY_WORDS)


def _retry_after(r) -> float | None:
    v = r.headers.get("retry-after")
    if v:
        try:
            return max(1.0, float(v))
        except ValueError:
            pass
    v = r.headers.get("x-ratelimit-reset")  # OpenRouter: epoch (ms or s) or seconds from now
    if v:
        try:
            t = float(v)
            if t > 1e12:
                t /= 1000.0
            wait = t - time.time() if t > 1e9 else t
            if wait > 0:
                return wait
        except ValueError:
            pass
    return None


_HEAVY_EFFORT = ("medium", "high", "xhigh")
# a 400/410/422 that says the MODEL is gone (Groq "model_decommissioned", Google "no longer available") is a 404
_GONE_RE = re.compile(r"(model[_ ]?(not[_ ]?found|decommissioned|does not exist)|models/\S+ is not found|"
                      r"no longer (available|supported)|has been (decommissioned|deprecated|removed)|unknown model|"
                      r"invalid model)", re.I)


def _model_gone(data, r) -> bool:
    code = ""
    if isinstance(data, dict) and isinstance(data.get("error"), dict):
        code = str(data["error"].get("code") or "")
    return bool(_GONE_RE.search(f"{_full_error(data, r)} {code}"))


def _think_retry(spec, extra: dict, max_tokens: int | None, est: int, tpm: int, plain: bool):
    """Optionally retry a length-stopped empty answer with lighter reasoning options.

    The returned legacy planner hint is not sent as an output limit; the retry only changes reasoning options.
    Provider quotas are considered when choosing effort. `plain` means extras were already dropped after a 400."""
    cap = config.THINK_RETRY_MAX_TOKENS
    if not max_tokens or cap <= 0:
        return None
    room = min(cap, int(tpm * 0.9) - est) if tpm else cap
    bigger = max(max_tokens, min(max(max_tokens * 2, max_tokens + 2048), room))
    lighter = dict(extra)
    effort = lighter.get("reasoning_effort")
    if effort in _HEAVY_EFFORT:
        lighter["reasoning_effort"] = "low"
    elif isinstance(lighter.get("reasoning"), dict) and lighter["reasoning"].get("effort") in _HEAVY_EFFORT:
        lighter["reasoning"] = {**lighter["reasoning"], "effort": "low"}  # OpenRouter's switch (thinking.py)
    elif effort is None and not plain and spec.provider == "gemini" and spec.model.startswith("gemini-"):
        lighter["reasoning_effort"] = "low"
    if bigger <= max_tokens and lighter == extra:
        return None
    return bigger, lighter


async def _try_model(client, spec, messages, temperature, max_tokens, timeout, retries, boost=None,
                     require_complete: bool = False, strict_options: bool = False,
                     include_reasoning: bool = False, tools: list[dict] | None = None) -> str | dict:
    """Return answer text, or raise _Skip(reason). The legacy boost state adjusts reasoning planning only; it does not
    send a provider output ceiling. Non-empty ``tools`` uses the non-streaming OpenAI-compatible path and returns a
    structured result. An empty response is not retried again in the same model attempt."""
    messages = _messages_for_provider(messages, spec.provider)
    tools_present = bool(tools)
    ok, why = health.available(spec)
    if not ok:
        raise _Skip(why)
    tpm = config.tpm_limit(spec)
    extra = dict(spec.extra)
    if boost:
        max_tokens, extra = boost[0], dict(boost[1])
    elif not strict_options:  # Open Models keeps its explicit model choice without council thinking inflation.
        max_tokens, extra, _lvl = thinking.plan(spec.provider, spec.model, extra, max_tokens, _est_tokens(messages),
                                                tpm, health.stage())
    # Adarsh does not impose an output-token ceiling. Reserve only the known prompt;
    # settle provider-reported prompt+completion usage when the call completes.
    need = _est_tokens(messages)
    if tpm and need > tpm * 0.9:
        raise _Skip(f"request too big for its {tpm} tokens/min limit", retry=False)
    rpm = config.rpm_limit(spec)

    prov = PROVIDERS[spec.provider]
    slot = spec.key_slot or ((prov.slots() or [1])[0])
    account_snapshot = {name: prov._need(name, slot) for name in prov.needs}
    api_key = prov.key(slot)
    if (not api_key and not getattr(prov, "optional_auth", False)) or any(not account_snapshot[name] for name in prov.needs):
        raise _Skip(f"{config.slot_env(prov.api_key_env, slot)} not set", retry=False)
    base_url = prov.base_url
    for name, value in account_snapshot.items():
        base_url = base_url.replace("{" + name + "}", value)
    headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
    if spec.provider == "openrouter":
        headers["X-Title"] = "multi-model-ensemble"
    own_qwen = spec.provider in getattr(config, "OWN_QWEN_PROVIDERS", ())
    if own_qwen:
        # loca.lt uses this header to suppress its interstitial page. It is not
        # an auth header and is safe to send with or without the optional key.
        headers["Bypass-Tunnel-Reminder"] = "1"
    accounting_context = health.capture_request_context(spec, api_key, account_snapshot)

    msgs = messages
    attempts, recovered, think_retried = 0, False, bool(boost)
    ollama_chat = (not tools_present and spec.provider == "open_models_server"
                   and getattr(config, "OPEN_MODELS_SERVER_PROTOCOL", "openai") == "ollama_chat")
    if ollama_chat:
        url = base_url
        headers = {**headers, "Bypass-Tunnel-Reminder": "1", "User-Agent": "curl/8.0"}
    else:
        url = f"{base_url}/chat/completions"
    stream = (not ollama_chat and not own_qwen and spec.provider in config.STREAM_PROVIDERS
              and hasattr(client, "stream"))
    while True:
        attempts += 1
        if ollama_chat:
            payload = {"messages": msgs, "stream": False,
                       "options": {"temperature": temperature}}
            if getattr(config, "OPEN_MODELS_SERVER_SEND_MODEL", False):
                payload["model"] = spec.model
        else:
            payload = {"model": spec.model, "messages": msgs, **extra}
            if tools_present:
                # Keep the caller's exact OpenAI function descriptors intact. Tool calls must never be streamed:
                # the parent validates names/arguments and applies its own bounds after receiving this raw list.
                payload["tools"] = tools
                payload["stream"] = False
            if temperature is not None:
                payload["temperature"] = temperature
            # Ignore legacy per-role budgets and Controller extras: output length is
            # left to the selected model/provider, never silently capped by Adarsh.
            for output_limit in ("max_tokens", "max_completion_tokens", "max_output_tokens"):
                payload.pop(output_limit, None)
            if own_qwen:
                # These fixed endpoints are intentionally non-streaming. Do
                # not let a global stream preference change their wire contract.
                payload["stream"] = False

        reservation_id = uuid.uuid4().hex if (rpm or tpm) else None
        reservation_key = health.request_window_key(spec, accounting_context) if reservation_id else None
        reserved = False
        request_noted = False
        sent = time.perf_counter()

        def close_reservation(actual_tokens: int | None = None) -> None:
            """Release planning TPM after this attempt while retaining a sent request's RPM count."""
            nonlocal reserved
            if not reserved or not reservation_id:
                return
            if request_noted:
                health.settle_slot(reservation_key, reservation_id, 0 if actual_tokens is None else actual_tokens)
            else:
                health.cancel_reservation(reservation_key, reservation_id)
            health.finish_reservation(reservation_id)
            reserved = False

        try:
            if reservation_id:
                got, wait = health.reserve_slot(reservation_key, rpm, int(tpm * 0.9), need, config.RL_MAX_WAIT_S,
                                                reservation_id=reservation_id,
                                                accounting_context=accounting_context)
                if not got:
                    if think_retried:  # this key's minute is used up: the bigger, lighter request goes to the model's
                        health.fail(spec, 15)  # next key (own tokens/min window); after the last key, the next model
                        raise _Skip("empty answer (ran out of tokens while thinking; no tokens/min room on this key for "
                                    "a bigger retry, next key tries it)", retry=False, boost=(max_tokens, extra))
                    raise _Skip("own rate window full" + (f" (retry in ~{int(wait)}s)" if wait else ""), retry_in=wait)
                reserved = True
                if wait > 0:
                    await asyncio.sleep(wait)
                    ok, why = health.available(spec)  # somebody may have hit a 429 for this model meanwhile
                    if not ok:
                        raise _Skip(why)
            async with _sem(spec.provider):
                health.note_request(spec, accounting_context)
                request_noted = True
                sent = time.perf_counter()  # the error text shows how long the connection lived, not the queue
                if stream:
                    r = await _post_stream(client, url, payload, headers, timeout, include_reasoning=include_reasoning)
                else:
                    post_kwargs = {"json": payload, "headers": headers, "timeout": timeout}
                    if own_qwen:
                        post_kwargs["follow_redirects"] = False
                    r = await client.post(url, **post_kwargs)
                    if ollama_chat and r.status_code == 200:
                        r = _ollama_chat_response(r)
        except httpx.HTTPError as e:
            close_reservation()
            health.provider_error(spec.provider, slot)
            if attempts <= retries and health.available(spec)[0]:
                await asyncio.sleep(1.0 * attempts)
                continue
            health.fail(spec, 30)
            raise _Skip(f"network error: {type(e).__name__} after {time.perf_counter() - sent:.0f}s")
        except BaseException:
            close_reservation()
            raise

        data = _json(r)
        code = r.status_code
        if code == 200 and isinstance(data, dict) and data.get("error") and not data.get("choices"):
            err = data["error"]  # OpenRouter sometimes reports upstream errors inside a 200
            c = err.get("code") if isinstance(err, dict) else None
            code = c if isinstance(c, int) else 502

        actual_tokens = None
        if code == 200 and isinstance(data, dict):
            usage = data.get("usage") or {}
            value = usage.get("total_tokens") if isinstance(usage, dict) else None
            if isinstance(value, (int, float)) and not isinstance(value, bool) and value >= 0:
                actual_tokens = int(value)
        close_reservation(actual_tokens)

        if code == 200:
            try:
                message = data["choices"][0]["message"]
                text = message.get("content") or ""
                reasoning = message.get("reasoning_content")
                if not isinstance(reasoning, str):
                    reasoning = message.get("reasoning")
                finish = data["choices"][0].get("finish_reason")
            except (KeyError, IndexError, TypeError, AttributeError):
                health.fail(spec, 30)
                raise _Skip("malformed response", retry=False, fallbackable=False)
            if not include_reasoning:
                text = _OPEN_THINK_RE.sub("", _THINK_RE.sub("", text)).strip()
            token_limited = str(finish or "").strip().lower() in {
                "length", "max_tokens", "max_tokens_reached", "max_output_tokens", "token_limit"
            }
            if require_complete and text and token_limited:
                health.fail(spec, 15)
                raise _Skip("incomplete answer (provider/model output limit reached)", retry=False,
                            whole_model=True, fallbackable=False)
            raw_tool_calls = message.get("tool_calls")
            tool_calls = raw_tool_calls if isinstance(raw_tool_calls, list) else []
            if tools_present and tool_calls:
                usage = (data.get("usage") or {}) if isinstance(data, dict) else {}
                tokens = usage.get("total_tokens") or (_est_tokens(msgs) + len(text) // 3)
                health.success(spec, int(tokens))
                if strict_options and token_limited:
                    text += "\n\n[Incomplete: provider/model output limit reached.]"
                result = {"text": text, "tool_calls": tool_calls, "finish_reason": finish}
                if include_reasoning and isinstance(reasoning, str) and reasoning.strip():
                    result["reasoning"] = reasoning
                return result
            if not text:
                if finish == "length" and not think_retried and not strict_options:
                    nxt = _think_retry(spec, extra, max_tokens, _est_tokens(msgs), tpm, recovered)
                    if nxt:  # same model, same key: more room for the answer and less thinking, once
                        think_retried = True
                        max_tokens, extra = nxt
                        need = _est_tokens(msgs)
                        continue
                health.fail(spec, 15)
                if finish == "length":
                    raise _Skip(
                        "empty answer (provider/model stopped during reasoning"
                        + (f", also after a retry with {max_tokens} tokens)" if think_retried else ")"),
                        retry=False, whole_model=True,
                    )
                raise _Skip(
                    "empty answer (model returned no content)",
                    retry=False,
                )
            usage = (data.get("usage") or {}) if isinstance(data, dict) else {}
            tokens = usage.get("total_tokens") or (_est_tokens(msgs) + len(text) // 3)
            health.success(spec, int(tokens))
            if strict_options and token_limited:
                text += "\n\n[Incomplete: provider/model output limit reached.]"
            if tools_present:
                result = {"text": text, "tool_calls": [], "finish_reason": finish}
                if include_reasoning and isinstance(reasoning, str) and reasoning.strip():
                    result["reasoning"] = reasoning
                return result
            if include_reasoning:
                result = {"text": text}
                if isinstance(reasoning, str) and reasoning.strip():
                    result["reasoning"] = reasoning
                return result
            return text

        if code == 429:
            wait, daily = _rate_info(r, data)
            health.rate_limited(spec, wait, daily)
            if daily:
                raise _Skip("rate limited (daily quota used up)", retry=False)
            raise _Skip("rate limited" + (f" (try again in {int(wait)}s)" if wait else ""), retry_in=wait)
        if code == 401:
            health.cooldown_key(spec, 3600)
            raise _Skip(f"auth failed (check API key {slot})", retry=False)
        if code == 402:
            health.cooldown_key(spec, 3600)
            raise _Skip(f"credits required (key {slot})", retry=False)
        if code == 403:
            health.cooldown(spec, 3600)
            raise _Skip(f"forbidden: {_error_text(data, r)}", retry=False)
        if code == 413:
            raise _Skip("request too large", retry=False, fallbackable=False)
        if code == 404 or (code in (400, 410, 422) and _model_gone(data, r)):
            why = f"model not found: {_error_text(data, r)}"
            health.model_gone(spec, why)  # every key of this model, saved: not called again until tomorrow
            raise _Skip(why, retry=False, whole_model=True)
        if code in (400, 422):
            if not recovered:  # maybe an unsupported extra param or system role: retry plain, once
                recovered, extra, msgs = True, {}, _merge_system(messages)
                continue
            health.fail(spec, 60)
            raise _Skip(f"bad request: {_error_text(data, r)}", retry=False, fallbackable=False)
        # 408 / 5xx / anything else
        if code in (408, 502, 503, 504):
            health.provider_error(spec.provider, slot)
        if attempts <= retries and health.available(spec)[0]:
            await asyncio.sleep(1.5 * attempts)
            continue
        health.fail(spec, 30)
        raise _Skip(f"HTTP {code}")


def expand_keys(chain: list) -> list:
    """Each model once per configured API key, in slot order: [m(key1), m(key2), m(key3), next model...].
    A model whose provider has no key at all stays in once, so the skip reason ("..._API_KEY not set") is reported."""
    out = []
    for c in chain:
        if c.key_slot:
            out.append(c)
            continue
        slots = PROVIDERS[c.provider].slots()
        out += [config.keyed(c, n) for n in slots] if slots else [c]
    return out


def balance(chain: list) -> list:
    """Stable provider-first chain, with no proactive cross-provider quota balancing.

    Keep the primary provider first, then providers in their original first-occurrence order.
    Within each provider preserve the role's model order. expand_keys then tries all configured
    keys of each model. Known-unavailable candidates remain skippable by the existing health guards.
    """
    groups: dict[str, list] = {}
    for candidate in chain:
        groups.setdefault(candidate.provider, []).append(candidate)
    return [candidate for group in groups.values() for candidate in group]


def _enabled_chain(spec: ModelSpec) -> list[ModelSpec]:
    """spec + fallbacks without models the owner disabled in ADARSH Controller (or deleted from the registry).
    Hard-coded config.use() chains (fact-check, learning, ...) also pass here, so a disabled model is never called.
    If nothing is left, the first enabled substitute on the same provider (then any provider) takes over."""
    disabled = getattr(config, "DISABLED_LABELS", frozenset()) or frozenset()
    cands = [spec] + [config.REGISTRY[label] for label in spec.fallbacks if label in config.REGISTRY]
    if not disabled:
        return cands
    kept = [c for c in cands if config.base_label(c.label) not in disabled]
    if kept:
        if config.base_label(spec.label) in disabled:  # keep the caller's role/extra on the new primary
            kept[0] = replace(kept[0], role=spec.role)
        return kept
    subs = getattr(config, "DISABLED_SUBSTITUTES", {}) or {}
    order = [spec.provider] + [p for p in subs if p != spec.provider]
    for provider in order:
        for label in subs.get(provider, []):
            if label in config.REGISTRY and label not in disabled:
                return [replace(config.REGISTRY[label], role=spec.role)]
    raise LLMError(f"{spec.role or spec.label}: every model in this chain is disabled in ADARSH Controller")


async def chat(
    client: httpx.AsyncClient,
    spec: ModelSpec,
    messages: list[dict],
    *,
    temperature: float | None = 0.4,
    max_tokens: int | None = None,
    timeout: float | None = None,
    retries: int = 1,
    budget: float | None = None,
    require_complete: bool = False,
    respect_model_timeout: bool = False,
) -> str:
    """budget = most seconds this whole call may take (all models together). None = no limit.
    timeout = seconds per model attempt for every model of the chain; None = each model's own value
    (config.model_timeout: every model 301 s by default, config.LLM_TIMEOUT_S). When require_complete is true, a
    nonempty answer stopped by the token limit is rejected and the next model in the chain is tried.
    respect_model_timeout also caps an explicit attempt timeout by the owner's model-specific value."""
    mode_limit = config.active_mode_timeout()
    if mode_limit is not None:
        budget = mode_limit if budget is None else min(float(budget), mode_limit)
    chain = expand_keys(balance(_enabled_chain(spec)))
    reasons: dict[str, str] = {}
    dead: set[str] = set()  # failed for a reason waiting will not fix: not tried again in round 2
    boosts: dict[str, tuple] = {}  # model -> bigger/lighter request its next key starts with (_Skip.boost)
    t_start = time.perf_counter()
    out_of_time = False
    for rnd in range(2):
        hints: list[float] = []
        for i, cand in enumerate(chain):
            if cand.label in dead:
                continue
            if budget and time.perf_counter() - t_start >= budget:
                reasons[cand.label] = "time budget used up"
                out_of_time = True
                break
            config.emit_call({"t": "try", "stage": health.stage(), "model": cand.label, "provider": cand.provider})
            try:
                # another key of the same model comes next: do not retry a 5xx / network error on this key, switch
                nxt = chain[i + 1] if i + 1 < len(chain) else None
                same_next = nxt is not None and config.base_label(nxt.label) == config.base_label(cand.label)
                limit = timeout if timeout is not None else config.model_timeout(cand)
                if respect_model_timeout:
                    limit = min(float(limit), config.model_timeout(cand))
                mode_limit = config.active_mode_timeout()
                if mode_limit is not None:
                    limit = min(float(limit), mode_limit)
                attempt_limit = max(0.001, float(limit))
                if budget:
                    remaining = float(budget) - (time.perf_counter() - t_start)
                    if remaining <= 0:
                        reasons[cand.label] = "time budget used up"
                        out_of_time = True
                        break
                    attempt_limit = min(attempt_limit, remaining)
                async with asyncio.timeout(attempt_limit):
                    text = await _try_model(client, cand, messages, temperature, max_tokens, attempt_limit,
                                            0 if same_next else retries, boosts.get(config.base_label(cand.label)),
                                            require_complete=require_complete)
            except TimeoutError:
                budget_exhausted = bool(budget and time.perf_counter() - t_start >= budget)
                reason = "time budget used up" if budget_exhausted else f"attempt timed out after {attempt_limit:g}s"
                reasons[cand.label] = reason
                health.fail(cand, 30)
                dead.add(cand.label)
                config.emit_call({"t": "fail", "stage": health.stage(), "model": cand.label,
                                  "provider": cand.provider, "why": reason})
                if budget_exhausted:
                    out_of_time = True
                    break
                continue
            except _Skip as e:
                reasons[cand.label] = str(e)
                config.emit_call({"t": "fail", "stage": health.stage(), "model": cand.label,
                                  "provider": cand.provider, "why": str(e)})
                if not e.retry:
                    dead.add(cand.label)
                    if e.whole_model:  # key 2 / key 3 of this model would run out of tokens the same way
                        dead.update(c.label for c in chain
                                    if config.base_label(c.label) == config.base_label(cand.label))
                    elif e.boost:
                        boosts[config.base_label(cand.label)] = e.boost
                elif e.retry_in is not None:
                    hints.append(e.retry_in)
                continue
            health.trace_add(spec, cand, True, messages=messages, output=text,
                             secs=time.perf_counter() - t_start, skips=reasons)
            config.emit_call({"t": "ok", "stage": health.stage(), "model": cand.label, "provider": cand.provider,
                              "asked": spec.label, "secs": round(time.perf_counter() - t_start, 1)})
            return text
        if out_of_time:
            break
        if rnd == 0:  # everyone is cooling down / rate limited: if a short wait helps, wait once and retry
            waits = [w for w in [health.wait_hint([c for c in chain if c.label not in dead]), *hints] if w is not None]
            wait = min(waits) if waits else None
            if wait is None or wait > config.RL_ROUND_WAIT_S:
                break
            if budget and time.perf_counter() - t_start + wait > budget:
                break
            await asyncio.sleep(wait + 0.5)
    health.trace_add(spec, spec, False, messages=messages, secs=time.perf_counter() - t_start, skips=reasons)
    config.emit_call({"t": "dead", "stage": health.stage(), "model": spec.label, "provider": spec.provider,
                      "why": "koi model jawab nahi de paya"})
    raise LLMError(f"{spec.role or spec.label}: no model could answer: {reasons}")


async def chat_single(
    client: httpx.AsyncClient,
    spec: ModelSpec,
    messages: list[dict],
    *,
    temperature: float | None = 0.4,
    max_tokens: int | None = None,
    timeout: float | None = None,
    retries: int = 1,
    budget: float | None = None,
    require_complete: bool = False,
    respect_model_timeout: bool = False,
    include_reasoning: bool = False,
    tools: list[dict] | None = None,
    unlimited_response_wait: bool = False,
    allow_reciprocal_fallback: bool = True,
) -> str | dict:
    """Call exactly ``spec``; only configured keys of that same provider/model may rotate.

    This is intentionally separate from :func:`chat`: the open-models picker has
    already selected one current registry alias and normally must fail rather than
    using ``_enabled_chain``'s disabled-chain substitutes or a cross-provider
    fallback.  The opt-in content mode is the sole exception: it rotates all
    three known slots of the exact selected Kimi/Gemini alias, then makes at most
    one reciprocal switch after a structured key exhaustion.  Its response wait
    is unlimited, while connect/write/pool transport phases remain finite.
    """
    tools_present = bool(tools)
    if spec.fallbacks:
        raise LLMError("strict single-model calls cannot carry fallbacks")
    alias = config.base_label(spec.label)
    current = config.REGISTRY.get(alias)
    disabled = getattr(config, "DISABLED_LABELS", frozenset()) or frozenset()
    disabled_providers = getattr(config, "DISABLED_PROVIDERS", frozenset()) or frozenset()
    if current is None or alias in disabled or current.provider in disabled_providers:
        raise LLMError(f"{alias}: selected model is missing or disabled")
    if current.provider != spec.provider or current.model != spec.model:
        raise LLMError(f"{alias}: selected model changed in the current Controller registry")
    # Rebuild only the exact selected spec, never a replacement from
    # DISABLED_SUBSTITUTES.  Preserve Controller-provided extras and role.
    exact = replace(current, label=alias, role=spec.role or "open_models", fallbacks=(), key_slot=spec.key_slot)
    content_mode = bool(unlimited_response_wait)
    if content_mode and alias not in _CONTENT_RECIPROCAL_FALLBACKS:
        raise LLMError(f"{alias}: unlimited response wait is only available for the content agents")
    if content_mode and (exact.provider, exact.model) != _CONTENT_IDENTITIES[alias]:
        raise LLMError(f"{alias}: content model identity changed; no substitute was called")
    if not content_mode:
        mode_limit = config.active_mode_timeout()
        if mode_limit is not None:
            budget = mode_limit if budget is None else min(float(budget), mode_limit)
    if content_mode:
        # Include absent slots as explicit, structured unavailable candidates.  This
        # records all known slots and prevents a configured slot from being skipped
        # merely because another slot is present.
        chain = [config.keyed(exact, slot) for slot in range(1, config.KEY_SLOTS + 1)]
        fallback_start = len(chain)
        fallback_alias = _CONTENT_RECIPROCAL_FALLBACKS.get(alias) if allow_reciprocal_fallback else None
        fallback_blocked_reason = ""
        fallback_spec = None
        if fallback_alias:
            candidate = config.REGISTRY.get(fallback_alias)
            disabled = getattr(config, "DISABLED_LABELS", frozenset()) or frozenset()
            disabled_providers = getattr(config, "DISABLED_PROVIDERS", frozenset()) or frozenset()
            if candidate is None:
                fallback_blocked_reason = "reciprocal fallback alias is missing from the current registry"
            elif (candidate.provider, candidate.model) != _CONTENT_IDENTITIES[fallback_alias]:
                fallback_blocked_reason = "reciprocal fallback identity changed; no substitute allowed"
            elif config.base_label(candidate.label) in disabled or candidate.provider in disabled_providers:
                fallback_blocked_reason = "reciprocal fallback is disabled by the current model policy"
            elif candidate.provider not in config.PROVIDERS or not config.PROVIDERS[candidate.provider].slots():
                fallback_blocked_reason = "reciprocal fallback has no configured API key"
            else:
                fallback_spec = replace(candidate, role=exact.role, fallbacks=())
                chain.extend(config.keyed(fallback_spec, slot) for slot in range(1, config.KEY_SLOTS + 1))
    else:
        chain = expand_keys([exact])
        fallback_start = len(chain)
        fallback_alias = None
        fallback_blocked_reason = ""
        fallback_spec = None
    reasons: dict[str, str] = {}
    dead: set[str] = set()
    boosts: dict[str, tuple] = {}
    started = time.perf_counter()
    switched = False
    primary_fallbackable = True
    rounds = 1 if content_mode else 2
    for round_no in range(rounds):
        hints: list[float] = []
        for index, candidate in enumerate(chain):
            if candidate.label in dead:
                continue
            if content_mode and index == fallback_start:
                if not primary_fallbackable:
                    break
                if fallback_alias and fallback_spec is not None:
                    latest = config.REGISTRY.get(fallback_alias)
                    if (latest is None or latest.provider != fallback_spec.provider or latest.model != fallback_spec.model
                            or config.base_label(latest.label) in (getattr(config, "DISABLED_LABELS", frozenset()) or frozenset())
                            or latest.provider in (getattr(config, "DISABLED_PROVIDERS", frozenset()) or frozenset())
                            or latest.provider not in config.PROVIDERS
                            or not config.PROVIDERS[latest.provider].slots()):
                        reasons[fallback_alias] = "reciprocal fallback changed, disabled, or has no configured API key"
                        break
                    fallback_spec = replace(latest, role=exact.role, fallbacks=())
                    chain[fallback_start:] = [config.keyed(fallback_spec, slot)
                                              for slot in range(1, config.KEY_SLOTS + 1)]
                if fallback_blocked_reason:
                    reasons[fallback_alias or "reciprocal-fallback"] = fallback_blocked_reason
                    break
                switched = True
            if not content_mode and budget and time.perf_counter() - started > budget:
                reasons[candidate.label] = "time budget used up"
                break
            config.emit_call({"t": "try", "stage": health.stage(), "model": candidate.label,
                              "provider": candidate.provider})
            try:
                next_candidate = chain[index + 1] if index + 1 < len(chain) else None
                same_model_next = (next_candidate is not None
                                   and config.base_label(next_candidate.label) == config.base_label(candidate.label)
                                   and next_candidate.provider == candidate.provider
                                   and next_candidate.model == candidate.model)
                if content_mode:
                    limit = _content_transport_timeout()
                else:
                    limit = timeout if timeout is not None else config.model_timeout(candidate)
                    if respect_model_timeout:
                        limit = min(float(limit), config.model_timeout(candidate))
                    mode_limit = config.active_mode_timeout()
                    if mode_limit is not None:
                        limit = min(float(limit), mode_limit)
                    if budget:
                        limit = min(float(limit), max(0.001, float(budget) - (time.perf_counter() - started)))
                try_kwargs = {
                    "require_complete": require_complete,
                    "strict_options": True,
                    "include_reasoning": include_reasoning,
                }
                if tools_present:
                    try_kwargs["tools"] = tools
                if content_mode:
                    text = await _try_model(
                        client, candidate, messages, temperature, max_tokens, limit,
                        0 if same_model_next else retries, boosts.get(config.base_label(candidate.label)),
                        **try_kwargs,
                    )
                else:
                    async with asyncio.timeout(limit):
                        text = await _try_model(
                            client, candidate, messages, temperature, max_tokens, limit,
                            0 if same_model_next else retries, boosts.get(config.base_label(candidate.label)),
                            **try_kwargs,
                        )
            except TimeoutError:
                reason = "network operation timed out" if content_mode else f"attempt timed out after {limit:g}s"
                reasons[candidate.label] = reason
                dead.add(candidate.label)
                health.fail(candidate, 30)
                config.emit_call({"t": "fail", "stage": health.stage(), "model": candidate.label,
                                  "provider": candidate.provider, "why": reason})
                continue
            except _Skip as exc:
                reasons[candidate.label] = str(exc)
                if index < fallback_start:
                    primary_fallbackable = primary_fallbackable and exc.fallbackable
                config.emit_call({"t": "fail", "stage": health.stage(), "model": candidate.label,
                                  "provider": candidate.provider, "why": str(exc)})
                if not exc.retry:
                    dead.add(candidate.label)
                    if exc.whole_model:
                        for affected in chain:
                            if config.base_label(affected.label) == config.base_label(candidate.label):
                                dead.add(affected.label)
                                reasons.setdefault(affected.label, "whole-model unavailable: " + str(exc))
                    elif exc.boost:
                        boosts[config.base_label(candidate.label)] = exc.boost
                elif exc.retry_in is not None:
                    hints.append(exc.retry_in)
                continue
            answer_text = text.get("text", "") if isinstance(text, dict) else text
            health.trace_add(exact, candidate, True, messages=messages, output=answer_text,
                             secs=time.perf_counter() - started, skips=reasons)
            config.emit_call({"t": "ok", "stage": health.stage(), "model": candidate.label,
                              "provider": candidate.provider, "asked": exact.label,
                              "secs": round(time.perf_counter() - started, 1)})
            if content_mode:
                if isinstance(text, dict):
                    out = dict(text)
                else:
                    out = {"text": text}
                out.update({"used": config.base_label(candidate.label), "provider": candidate.provider,
                            "model": candidate.model,
                            "fallback": bool(switched), "fallback_from": exact.label if switched else None})
                return out
            if tools_present:
                return text
            return text if include_reasoning else answer_text
        if not content_mode and round_no == 0:
            waits = [w for w in [health.wait_hint([c for c in chain if c.label not in dead]), *hints]
                     if w is not None]
            wait = min(waits) if waits else None
            if wait is None or wait > config.RL_ROUND_WAIT_S:
                break
            if budget and time.perf_counter() - started + wait > budget:
                break
            await asyncio.sleep(wait + 0.5)
    health.trace_add(exact, exact, False, messages=messages, secs=time.perf_counter() - started, skips=reasons)
    config.emit_call({"t": "dead", "stage": health.stage(), "model": exact.label,
                      "provider": exact.provider, "why": "selected model could not answer"})
    if content_mode:
        if fallback_blocked_reason and fallback_alias:
            reasons.setdefault(fallback_alias, fallback_blocked_reason)
        raise KeySlotsExhausted(exact.label, reasons, fallbackable=primary_fallbackable and not switched)
    if reasons and all("timed out" in reason for reason in reasons.values()):
        raise LLMError(f"{exact.label}: selected model timed out on its configured keys; no other model was called: {reasons}")
    raise LLMError(f"{exact.role or exact.label}: selected model could not answer: {reasons}")
