"""API/server side of the separate ``open_models`` chat mode.

This module is intentionally narrow.  The offline backend belongs to the native
bridge; Python never imports a local runtime and never falls back from offline to
an API model.  API discovery is a projection of the current Controller-rebuilt
``config.REGISTRY`` for Controller models, with an optional bounded live listing
from the explicitly configured self-hosted OpenAI-compatible server.
"""
from __future__ import annotations

import asyncio
import json
import math
import re
import time
import weakref
from dataclasses import replace

import httpx

import config
import health
import llm


MAX_HISTORY_ITEMS = 40
MAX_HISTORY_ITEM_CHARS = 2000
MAX_CONTEXT_TURNS = 6
MAX_CONTEXT_CHARS = 2000
MAX_TEXT_CHARS = 8000

_DEFAULTS = {"context": 2048, "max_tokens": 512, "temperature": 0.7}
_ALLOWED_OPTIONS = {"backend", "model", "context", "max_tokens", "temperature"}
SERVER_LIST_TIMEOUT_S = 8.0
SERVER_LIST_MAX_BYTES = 1024 * 1024
SERVER_LIST_MAX_IDS = 100
SERVER_MODEL_ID_RE = re.compile(r"^[A-Za-z0-9@][A-Za-z0-9._:/@+-]{0,199}$")
SERVER_LIST_ERROR = "Self-hosted model listing is unavailable."
_SERVER_BINDING_LOCKS = weakref.WeakKeyDictionary()

class OpenModelsError(ValueError):
    """A clear, user-safe open-models request error."""


def _error(message: str, *, code: str = "invalid_request") -> dict:
    return {"ok": False, "code": code, "error": str(message)[:300], "uiMode": "open_models"}


def _local_only() -> dict:
    return {
        "ok": False,
        "code": "local_only",
        "error": "Open Models offline mode runs locally on the phone; it is not handled by Python or the API server.",
    }


def _provider_ready(provider: str) -> bool:
    """Credential-presence projection only; do not perform health checks or network probes."""
    prov = config.PROVIDERS.get(provider)
    return bool(prov and prov.slots())


def catalog() -> dict:
    """Return the exact API catalog contract from the current registry snapshot."""
    disabled = getattr(config, "DISABLED_LABELS", frozenset()) or frozenset()
    rows = []
    for alias, spec in config.REGISTRY.items():
        # Temporary self-hosted aliases exist only while a strict chat call is bound.
        if alias.startswith(("server:", "manual-server:")):
            continue
        enabled = config.base_label(alias) not in disabled
        rows.append({
            "id": alias,
            "name": alias,
            "provider": spec.provider,
            "model": spec.model,
            "ready": bool(enabled and _provider_ready(spec.provider)),
        })
    return {"ok": True, "models": rows}


def _server_provider() -> tuple[config.Provider, str]:
    provider = config.PROVIDERS.get("open_models_server")
    if not provider or not provider.endpoint_configured:
        raise OpenModelsError("Self-hosted server is not configured.")
    try:
        base_url = config.validate_open_models_server_url(provider.base_url)
    except (AttributeError, TypeError, ValueError):
        raise OpenModelsError("Self-hosted server is not configured.") from None
    return provider, base_url


def _server_headers(provider: config.Provider) -> dict:
    headers = {"Accept": "application/json"}
    slots = provider.slots()
    key = provider.key(slots[0]) if slots else ""
    if key:
        headers["Authorization"] = f"Bearer {key}"
    return headers


def _safe_server_model_id(value: object) -> bool:
    return type(value) is str and len(value) <= 200 and bool(SERVER_MODEL_ID_RE.fullmatch(value))


async def _read_server_body(response) -> bytes:
    if response.status_code != 200:
        raise ValueError("server request failed")
    content_length = response.headers.get("content-length") if response.headers else None
    if content_length is not None:
        try:
            declared_length = int(content_length)
        except (TypeError, ValueError):
            declared_length = None  # malformed lengths are not trusted; streamed cap still applies
        if declared_length is not None and declared_length > SERVER_LIST_MAX_BYTES:
            raise ValueError("server response too large")
    body = bytearray()
    async for chunk in response.aiter_bytes(chunk_size=64 * 1024):
        if not isinstance(chunk, (bytes, bytearray)) or len(body) + len(chunk) > SERVER_LIST_MAX_BYTES:
            raise ValueError("server response too large")
        body.extend(chunk)
    return bytes(body)


def _parse_server_model_ids(payload: bytes) -> list[str]:
    try:
        document = json.loads(payload.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise ValueError("invalid server model list") from None
    if not isinstance(document, dict):
        raise ValueError("invalid server model list")
    if isinstance(document.get("data"), list):
        entries, id_field = document["data"], "id"
    elif isinstance(document.get("models"), list):
        entries = document["models"]
        id_field = "name"
    else:
        raise ValueError("invalid server model list")
    if len(entries) > SERVER_LIST_MAX_IDS:
        raise ValueError("too many server models")
    ids, seen = [], set()
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        model_id = entry.get(id_field)
        if id_field == "name" and model_id is None:
            model_id = entry.get("id")
        if _safe_server_model_id(model_id) and model_id not in seen:
            seen.add(model_id)
            ids.append(model_id)
    return ids


async def _fetch_server_model_ids() -> list[str]:
    """Fetch the current bounded ID allowlist without proxies, redirects, or body leakage."""
    provider, base_url = _server_provider()
    url = f"{base_url}/models"
    headers = _server_headers(provider)
    timeout = httpx.Timeout(SERVER_LIST_TIMEOUT_S)
    async with asyncio.timeout(SERVER_LIST_TIMEOUT_S):
        async with httpx.AsyncClient(
            verify=True,
            follow_redirects=False,
            trust_env=False,
            timeout=timeout,
        ) as client:
            async with client.stream(
                "GET", url, headers=headers, timeout=SERVER_LIST_TIMEOUT_S
            ) as response:
                body = await _read_server_body(response)
    return _parse_server_model_ids(body)


def _server_model_is_registered(model_id: str) -> bool:
    return any(
        spec.provider == "open_models_server" and spec.model == model_id
        for alias, spec in config.REGISTRY.items()
        if not alias.startswith(("server:", "manual-server:"))
    )


def _server_binding_lock(alias: str) -> asyncio.Lock:
    loop = asyncio.get_running_loop()
    per_loop = _SERVER_BINDING_LOCKS.get(loop)
    if per_loop is None:
        per_loop = {}
        _SERVER_BINDING_LOCKS[loop] = per_loop
    return per_loop.setdefault(alias, asyncio.Lock())


async def _catalog_with_server() -> dict:
    result = catalog()
    if getattr(config, "OPEN_MODELS_SERVER_PROTOCOL", "openai") == "ollama_chat":
        return result
    provider = config.PROVIDERS.get("open_models_server")
    if not provider or not provider.endpoint_configured:
        return result
    try:
        model_ids = await _fetch_server_model_ids()
    except Exception:
        # Do not surface transport errors, provider bodies, URL details, or auth-shaped text.
        result["server_error"] = SERVER_LIST_ERROR
        return result
    represented = {
        spec.model for alias, spec in config.REGISTRY.items()
        if spec.provider == "open_models_server" and not alias.startswith(("server:", "manual-server:"))
    }
    result["models"].extend({
        "id": f"server:{model_id}",
        "name": model_id,
        "provider": "open_models_server",
        "model": model_id,
        "ready": True,
    } for model_id in model_ids if model_id not in represented)
    return result


async def _resolve_server_model(alias: str) -> config.ModelSpec:
    if not alias.startswith("server:"):
        raise OpenModelsError("Self-hosted model selection is invalid.")
    model_id = alias[len("server:"):]
    if not _safe_server_model_id(model_id):
        raise OpenModelsError("Self-hosted model selection is invalid.")
    try:
        provider, _base_url = _server_provider()
        current_ids = await _fetch_server_model_ids()
    except Exception:
        raise OpenModelsError("Self-hosted model is unavailable.") from None
    if model_id not in current_ids or _server_model_is_registered(model_id):
        raise OpenModelsError("Self-hosted model is unavailable or no longer listed.")
    disabled = getattr(config, "DISABLED_LABELS", frozenset()) or frozenset()
    existing = config.REGISTRY.get(alias)
    if alias in disabled or (existing is not None and (
        existing.provider != "open_models_server" or existing.model != model_id
    )):
        raise OpenModelsError("Self-hosted model is unavailable.")
    if not provider.endpoint_configured:
        raise OpenModelsError("Self-hosted model is unavailable.")
    return config.ModelSpec(
        label=alias,
        provider="open_models_server",
        model=model_id,
        role="open_models",
        fallbacks=(),
    )


def _resolve_manual_server_model(alias: str) -> config.ModelSpec:
    """Resolve an owner-entered model ID without probing the self-hosted server."""
    prefix = "manual-server:"
    model_id = alias[len(prefix):] if isinstance(alias, str) and alias.startswith(prefix) else ""
    if not _safe_server_model_id(model_id):
        raise OpenModelsError("Self-hosted model selection is invalid.")
    try:
        _server_provider()
    except OpenModelsError:
        raise OpenModelsError("Self-hosted server is not configured.") from None
    if alias in config.REGISTRY:
        raise OpenModelsError("Self-hosted model is unavailable.")
    disabled = getattr(config, "DISABLED_LABELS", frozenset()) or frozenset()
    if alias in disabled:
        raise OpenModelsError("Self-hosted model is unavailable.")
    return config.ModelSpec(
        label=alias,
        provider="open_models_server",
        model=model_id,
        role="open_models",
        fallbacks=(),
    )


def _backend(value) -> str:
    if type(value) is not str or value not in {"api", "offline"}:
        raise OpenModelsError("open_models.backend must be exactly 'api' or 'offline'.")
    return value


def _finite_number(value, name: str, low: float, high: float) -> float:
    # bool is an int subclass, but is not a valid numeric option here.
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise OpenModelsError(f"open_models.{name} must be a finite number.")
    try:
        number = float(value)
    except (OverflowError, ValueError):
        raise OpenModelsError(f"open_models.{name} must be a finite number.") from None
    if not math.isfinite(number):
        raise OpenModelsError(f"open_models.{name} must be a finite number.")
    if not low <= number <= high:
        raise OpenModelsError(f"open_models.{name} must be between {low:g} and {high:g}.")
    return number


def _integer(value, name: str, low: int, high: int) -> int:
    if type(value) is not int or not low <= value <= high:
        raise OpenModelsError(f"open_models.{name} must be an integer from {low} to {high}.")
    return value


def _options(raw: dict, *, require_model: bool = True) -> dict:
    if not isinstance(raw, dict):
        raise OpenModelsError("open_models must be an object.")
    unknown = set(raw) - _ALLOWED_OPTIONS
    if unknown:
        raise OpenModelsError("open_models has unsupported fields.")
    backend = _backend(raw.get("backend"))
    out = {"backend": backend}
    if require_model:
        model = raw.get("model")
        if type(model) is not str or not model.strip():
            raise OpenModelsError("open_models.model must be a registry alias.")
        out["model"] = model
    for name, default in _DEFAULTS.items():
        value = raw.get(name, default)
        if name == "context":
            out[name] = _integer(value, name, 512, 4096)
        elif name == "max_tokens":
            out[name] = _integer(value, name, 1, 2048)
        else:
            out[name] = _finite_number(value, name, 0.0, 2.0)
    if out["max_tokens"] > out["context"]:
        raise OpenModelsError("open_models.max_tokens cannot exceed the context output reserve.")
    return out


def _resolve(alias) -> object:
    if type(alias) is not str or not alias.strip():
        raise OpenModelsError("open_models.model must be a registry alias.")
    # Exact alias lookup is intentional: no provider/model IDs, arbitrary models,
    # fallback labels, or rebindings are accepted by this mode.
    spec = config.REGISTRY.get(alias)
    if spec is None:
        raise OpenModelsError(f"Open Models model alias '{alias}' is missing from the current Controller registry.")
    disabled = getattr(config, "DISABLED_LABELS", frozenset()) or frozenset()
    if config.base_label(alias) in disabled:
        raise OpenModelsError(f"Open Models model '{alias}' is disabled by the current Controller configuration.")
    if spec.provider not in config.PROVIDERS:
        raise OpenModelsError(f"Open Models model '{alias}' has an unsupported provider in the current registry.")
    if not _provider_ready(spec.provider):
        raise OpenModelsError(
            f"Open Models model '{alias}' is not ready: credentials for provider '{spec.provider}' are missing."
        )
    # Explicitly clear any chain.  chat_single rechecks the registry and refuses
    # to rebind if Controller state changes between selection and transport.
    return replace(spec, label=alias, role="open_models", fallbacks=())


def _history(body: dict, current: str) -> str:
    """Build the same small current-chat context shape as the UI, fail-closed."""
    access = body.get("access") if isinstance(body.get("access"), dict) else {}
    if access.get("currentChat") is False:
        return ""
    allow_personal = access.get("personalOnline") is True
    raw = body.get("history")
    if not isinstance(raw, list):
        return ""
    turns = []
    for item in raw[-MAX_HISTORY_ITEMS:]:
        if not isinstance(item, dict) or item.get("localOnly") is True:
            continue
        if item.get("personalContext") is True and not allow_personal:
            continue
        text = item.get("text")
        if not isinstance(text, str) or not text.strip():
            continue
        turns.append({"role": "user" if item.get("role") == "user" else "assistant",
                      "text": text[:MAX_HISTORY_ITEM_CHARS].strip()})
    if turns and turns[-1]["role"] == "user" and turns[-1]["text"].strip() == current.strip():
        turns.pop()
    lines, used = [], 0
    for item in reversed(turns[-MAX_CONTEXT_TURNS:]):
        line = f"{'User' if item['role'] == 'user' else 'Assistant'}: {item['text']}"
        if used + len(line) > MAX_CONTEXT_CHARS:
            break
        lines.append(line)
        used += len(line)
    if not lines:
        return ""
    return "\n\n[Earlier in this chat, context only]\n" + "\n".join(reversed(lines))


def _validate_chat(body: dict) -> tuple[dict, str, list[dict]]:
    raw = body.get("open_models")
    options = _options(raw)
    if options["backend"] == "offline":
        raise OpenModelsError("__LOCAL_ONLY__")
    attachments = body.get("attachments")
    if attachments:
        raise OpenModelsError("Open Models API chat is text-only; remove attachments and try again.")
    source = body.get("source", "auto")
    if source != "auto" or body.get("answers"):
        raise OpenModelsError("Open Models API chat does not accept Manual or Hybrid answers; use text with source='auto'.")
    text = body.get("text")
    if type(text) is not str or not text.strip():
        raise OpenModelsError("Open Models API chat needs a non-empty text message.")
    text = text.strip()
    if len(text) > MAX_TEXT_CHARS:
        raise OpenModelsError(f"Open Models text is limited to {MAX_TEXT_CHARS} characters.")
    history = [{"role": "user", "content": text + _history(body, text)}]
    # This is a client-side estimate, not a remote tokenizer or server KV setting.
    # Drop optional prior context as a whole; never silently truncate the question.
    if llm._est_tokens(history) + options["max_tokens"] > options["context"]:
        history = [{"role": "user", "content": text}]
    if llm._est_tokens(history) + options["max_tokens"] > options["context"]:
        raise OpenModelsError("Question and output reserve exceed the estimated context budget; shorten the question or adjust the limits.")
    return options, text, history


async def _chat(body: dict) -> dict:
    try:
        options, _text, user_messages = _validate_chat(body)
    except OpenModelsError as exc:
        if str(exc) == "__LOCAL_ONLY__":
            return _local_only()
        return _error(str(exc))
    try:
        alias = options["model"]
        if alias.startswith("server:"):
            spec = await _resolve_server_model(alias)
        elif alias.startswith("manual-server:"):
            spec = _resolve_manual_server_model(alias)
        else:
            spec = _resolve(alias)
    except OpenModelsError as exc:
        return _error(str(exc), code="model_unavailable")

    dynamic_server = spec.provider == "open_models_server" and spec.label.startswith("server:")
    temporary_server = spec.provider == "open_models_server" and spec.label.startswith(
        ("server:", "manual-server:")
    )
    messages = user_messages
    started = time.perf_counter()
    previous_stage = health.stage()
    trace = health.start_trace(False)
    health.set_stage("open_models")

    async def invoke_selected():
        async with llm.make_client() as client:
            return await llm.chat_single(
                client,
                spec,
                messages,
                temperature=options["temperature"],
                max_tokens=options["max_tokens"],
                budget=config.mode_timeout("standard"),
                include_reasoning=True,
            )

    try:
        if temporary_server:
            # chat_single strictly checks REGISTRY immediately before transport.
            # Serialize this temporary binding per remote ID so concurrent requests
            # cannot observe or remove each other's ephemeral alias.
            async with _server_binding_lock(spec.label):
                if dynamic_server and _server_model_is_registered(spec.model):
                    return _error("Self-hosted model is unavailable.", code="model_unavailable")
                if spec.label in config.REGISTRY:
                    return _error("Self-hosted model is unavailable.", code="model_unavailable")
                config.REGISTRY[spec.label] = spec
                try:
                    generated = await invoke_selected()
                finally:
                    if config.REGISTRY.get(spec.label) is spec:
                        config.REGISTRY.pop(spec.label, None)
        else:
            generated = await invoke_selected()
    except llm.LLMError as exc:
        if spec.provider == "open_models_server":
            return _error("Open Models could not answer with the selected self-hosted model.", code="model_error")
        return _error(f"Open Models could not answer with '{spec.label}': {str(exc)}", code="model_error")
    except Exception:
        return _error("Open Models encountered a temporary transport error; try again.", code="transport_error")
    finally:
        health.set_stage(previous_stage)
    if isinstance(generated, dict):
        answer = generated.get("text") if isinstance(generated.get("text"), str) else ""
        reasoning = generated.get("reasoning") if isinstance(generated.get("reasoning"), str) else ""
    else:
        answer, reasoning = generated, ""
    result = {
        "type": "text",
        "text": answer,
        "openModel": {"backend": "api", "model": spec.label, "provider": spec.provider, "remote_model": spec.model},
        "incomplete": answer.endswith("[Incomplete: output token limit reached.]"),
        "uiMode": "open_models",
        "steps": [f"Open Models · {spec.label} · {time.perf_counter() - started:.1f}s"],
        "calls": [{"stage": "open_models", "model": str(row.get("used", spec.label))[:100],
                   "asked": spec.label, "provider": spec.provider, "ok": bool(row.get("ok")),
                   "secs": row.get("secs"),
                   "fails": [llm._redact_sensitive(v) for v in list((row.get("skips") or {}).values())[:3]]}
        for row in trace[-8:]],
    }
    if reasoning.strip():
        result["reasoning"] = reasoning
    return result


async def handle(body: dict) -> dict:
    """Handle management or chat requests; called before all local/Standard paths."""
    if not isinstance(body, dict):
        return _error("Request body must be an object.")
    management = body.get("open_models")
    if isinstance(management, dict) and management.get("op") is not None:
        op = management.get("op")
        if op != "models":
            return _error("open_models.op must be 'models'.")
        if set(management) != {"op", "backend"}:
            return _error("open_models catalog requests accept only op='models' and backend='api'.")
        try:
            management_options = dict(management)
            management_options.pop("op", None)
            options = _options(management_options, require_model=False)
        except OpenModelsError as exc:
            return _error(str(exc))
        if options["backend"] == "offline":
            return _local_only()
        return await _catalog_with_server()
    if body.get("mode") != "open_models":
        return _error("Open Models request must set mode='open_models'.")
    return await _chat(body)
