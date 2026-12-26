"""Entry points the Android app calls through Chaquopy. No web server: Kotlin calls these directly.

Order matters: init() must run before the engine modules are imported, because health.py reads
USAGE_FILE at import time and config.py reads the process environment.
"""
import asyncio
import collections
import json
import os
import re
import sys
import threading
from dataclasses import replace

# keep in sync with config.SECRET_ENVS (not imported here: config must load after init()).
# 3 key slots per provider: X, X_2, X_3 (Cloudflare: token + account id per slot), plus Tavily.
# Legacy Controller Open Models slots stay intact; app-owned Qwen keys are
# additional non-Controller settings.
_SLOTTED = ("GROQ_API_KEY", "GEMINI_API_KEY", "OPENROUTER_API_KEY",
            "CLOUDFLARE_API_TOKEN", "CLOUDFLARE_ACCOUNT_ID", "NVIDIA_API_KEY",
            "OPEN_MODELS_SERVER_API_KEY")
LOCAL_OPEN_MODELS_SERVER_KEY = "ADARSH_OPEN_MODELS_SERVER_API_KEY"
OWN_QWEN_KEY_NAMES = ("ADARSH_QWEN27_API_KEY", "ADARSH_QWEN35_API_KEY")
KEY_NAMES = (tuple(n if s == 1 else f"{n}_{s}" for s in (1, 2, 3) for n in _SLOTTED)
             + ("TAVILY_API_KEY", LOCAL_OPEN_MODELS_SERVER_KEY) + OWN_QWEN_KEY_NAMES)
SOCIAL_KEY_NAMES = {"youtube": "ADARSH_YOUTUBE_ACCESS_TOKEN",
                    "instagram": "ADARSH_INSTAGRAM_ACCESS_TOKEN"}
_ready = False
_controller_state = {"ok": True, "source": "bundled", "active": False}
_open_models_server_base: tuple[str, bool] | None = None
_MAX_LOCAL_API_KEY_LENGTH = 8192
_ERROR_SECRET_PATTERNS = (
    re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._~+/=-]+"),
    re.compile(r"(?i)\b(?:sk-|gsk_|nvapi-|AIza)[A-Za-z0-9._~+/=-]+"),
    re.compile(r"(?i)([?&]key=)[^&\s]+"),
)


def init(files_dir: str, controller_cache: str = "", controller_pending: str = "") -> str:
    """Set private paths and apply cached data config before routing/health modules are imported."""
    global _ready, _controller_state, _open_models_server_base
    os.makedirs(files_dir, exist_ok=True)
    os.environ["USAGE_FILE"] = os.path.join(files_dir, "usage.json")
    if controller_cache:
        os.environ["CONTROLLER_CONFIG_FILE"] = controller_cache
    os.environ["LESSONS_FILE"] = os.path.join(files_dir, "lessons.json")
    os.environ["SITES_DIR"] = os.path.join(files_dir, "sites")  # Website Builder projects (app-private)
    os.environ["TTS_DIR"] = os.path.join(files_dir, "tts")  # natural-voice clips (MediaPlayer plays the file)
    os.environ["GENERATED_MEDIA_DIR"] = os.path.join(files_dir, "generated_media")
    # Runtime state belongs to app-private storage, never extracted bundled skill assets.
    workspace = os.path.join(files_dir, "content_agents")
    os.makedirs(workspace, mode=0o700, exist_ok=True)
    os.environ["ADARSH_AGENT_WORKSPACE"] = os.path.abspath(workspace)
    os.environ.setdefault("CHAT_MODE", "fast")  # phone default: fewer models, less quota
    # Kotlin fetches over pinned-to-project HTTPS before Python starts and leaves only a candidate config file.
    # The adapter validates it, promotes it atomically as last-known-good, then loads config/mode_plans.
    import controller_config
    _controller_state = controller_config.apply_files(controller_cache or None, controller_pending or None)
    import config
    # Native Engine copies the build-time sanitized reference here before Python init.
    # source_review derives all state/result paths from this app-private directory; no
    # caller-provided source path is accepted.
    import source_review
    source_review.configure(files_dir)
    server = config.PROVIDERS["open_models_server"]
    _open_models_server_base = (server.base_url, server.endpoint_configured)
    _ready = True
    return json.dumps(_controller_state)


def reload_controller_config(cache_path: str = "", pending_path: str = "") -> str:
    """Apply newly fetched config only when the Android bridge has confirmed no active request."""
    global _controller_state, _open_models_server_base
    import controller_config
    _controller_state = controller_config.apply_files(cache_path or None, pending_path or None)
    import config
    server = config.PROVIDERS["open_models_server"]
    # Capture the fresh Controller/bundled endpoint before native code reapplies its local override.
    _open_models_server_base = (server.base_url, server.endpoint_configured)
    return json.dumps(_controller_state)


def controller_reports() -> str:
    """Prompt-free absolute daily usage reports for paired-device snapshots."""
    import health
    return json.dumps(health.controller_reports(), separators=(",", ":"))


def usage_request_count() -> int:
    import health
    return int((health.report().get("totals") or {}).get("req") or 0)


def set_key(name: str, value: str) -> bool:
    if name not in KEY_NAMES:
        return False
    if name == LOCAL_OPEN_MODELS_SERVER_KEY:
        if not isinstance(value, str) or len(value) > _MAX_LOCAL_API_KEY_LENGTH:
            return False
        if any(ord(char) < 32 or ord(char) == 127 for char in value):
            return False
        value = value.strip()
    old = os.environ.get(name, "")
    if value:
        os.environ[name] = value.strip()
    else:
        os.environ.pop(name, None)
    if os.environ.get(name, "") != old and name != "TAVILY_API_KEY":
        _forget_marks(name)
    return True


def set_open_models_server_url(url: str) -> str:
    """Validate and apply the app-local endpoint; empty restores the active Controller/bundled endpoint."""
    global _open_models_server_base
    try:
        if not isinstance(url, str):
            raise ValueError
        import config

        current = config.PROVIDERS["open_models_server"]
        if url == "":
            base_url, configured = _open_models_server_base or (
                config.OPEN_MODELS_SERVER_DEFAULT_URL, False
            )
            config.PROVIDERS["open_models_server"] = replace(
                current, base_url=base_url, endpoint_configured=configured
            )
            return json.dumps({"ok": True, "base_url": ""})

        validated = config.validate_open_models_server_url(url)
        config.PROVIDERS["open_models_server"] = replace(
            current, base_url=validated, endpoint_configured=True
        )
        return json.dumps({"ok": True, "base_url": validated})
    except (ValueError, TypeError):
        return json.dumps({"ok": False, "error": "Invalid self-hosted server URL."})


def set_open_models_server_protocol(protocol: str, send_model: bool) -> bool:
    """Apply app-local wire-protocol choices without writing them to Controller state."""
    if type(protocol) is not str or protocol not in {"openai", "ollama_chat"} or type(send_model) is not bool:
        return False
    import config

    config.OPEN_MODELS_SERVER_PROTOCOL = protocol
    config.OPEN_MODELS_SERVER_SEND_MODEL = send_model
    return True


def _forget_marks(env_name: str) -> None:
    """A changed key gets a fresh start: its provider's saved "daily quota used up" / "model gone" marks are dropped."""
    provider = next((p for p, prefix in (("groq", "GROQ_"), ("gemini", "GEMINI_"), ("openrouter", "OPENROUTER_"),
                                         ("cloudflare", "CLOUDFLARE_"), ("nvidia", "NVIDIA_"),
                                         ("open_models_server", "OPEN_MODELS_SERVER_"),
                                         ("open_models_server", "ADARSH_OPEN_MODELS_SERVER_"),
                                         ("qwen27", "ADARSH_QWEN27_API_KEY"),
                                         ("qwen35", "ADARSH_QWEN35_API_KEY")) if env_name.startswith(prefix)), "")
    if not provider or "health" not in sys.modules:
        return  # engine not loaded yet: nothing in memory, and the next load reads the file as it is
    try:
        sys.modules["health"].forget_provider(provider)
    except Exception:  # never let a key save fail because of the skip list
        pass


def lessons(op_json: str) -> str:
    """Lessons list/add/edit/delete/clear. Plain file work: no model, no API key, no foreground service."""
    import lessons as store

    try:
        op = json.loads(op_json)
        if not isinstance(op, dict):
            raise ValueError
    except ValueError:
        return json.dumps({"ok": False, "error": "Request samajh nahi aaya."})
    return json.dumps(store.handle_op(op))


def set_social_token(platform: str, token: str) -> bool:
    """Native-only OAuth token injection; never read from a chat request or Controller bundle."""
    name = SOCIAL_KEY_NAMES.get(platform)
    if not name or not isinstance(token, str) or len(token) > 8192:
        return False
    token = re.sub(r"(?i)^Bearer\s+", "", token.strip())
    if token and any(ord(ch) < 33 or ord(ch) == 127 for ch in token):
        return False
    if token:
        os.environ[name] = token
    else:
        os.environ.pop(name, None)
    return True


def social_account(request_json: str) -> str:
    """Separate native account management; generic chat/HTTP never dispatches these operations."""
    try:
        import agent_runtime
        request = json.loads(request_json)
        return json.dumps(agent_runtime.host_account_op(request), ensure_ascii=False)
    except Exception as exc:
        return json.dumps({"ok": False, "status": "BLOCKED", "error": getattr(exc, "code", type(exc).__name__)})


def publish_social_action(action_id: str, action_digest: str, packet_digest: str) -> str:
    """Called only after the native exact-packet dialog's affirmative user gesture."""
    try:
        import agent_runtime
        value = _run_cancellable(lambda: agent_runtime.host_publish(action_id, action_digest, packet_digest), None, None)
        return json.dumps({"ok": True, **value}, ensure_ascii=False)
    except Exception as exc:
        return json.dumps({"ok": False, "status": "BLOCKED", "error": getattr(exc, "code", type(exc).__name__)})


def _scrub(text: str) -> str:
    for n in (*KEY_NAMES, *SOCIAL_KEY_NAMES.values()):
        v = os.environ.get(n)
        if v and (n == LOCAL_OPEN_MODELS_SERVER_KEY or len(v) > 6):
            text = text.replace(v, "***")
    for pattern in _ERROR_SECRET_PATTERNS:
        text = pattern.sub(lambda m: (m.group(1) if m.lastindex else "") + "***", text)
    return text


def _text(msg: str) -> str:
    return json.dumps({"type": "text", "text": _scrub(msg)[:3000]})


async def _offline_search_request(request: dict) -> dict:
    """Search-only tool for Offline Open Models. Query leaves the phone; no model/provider answer call occurs."""
    query = request.get("query")
    if not isinstance(query, str) or not 2 <= len(query.strip()) <= 500:
        return {"ok": False, "status": "unavailable", "sources": [], "error": "Search query must be 2..500 characters."}
    import httpx
    import research
    try:
        async with httpx.AsyncClient(follow_redirects=False, timeout=20) as client:
            rows = await research.search_only(client, query.strip(), max_sources=4)
        return {"ok": True, "status": "found" if rows else "no_results", "sources": rows}
    except Exception as exc:
        return {"ok": False, "status": "unavailable", "sources": [], "error": f"Search unavailable ({type(exc).__name__})."}


def status() -> str:
    import config

    return json.dumps(
        {
            "ready": _ready,
            "android": config.ON_ANDROID,
            "code_proofs": config.CODE_EXEC_SUPPORTED,
            "providers": {k: bool(v.slots()) for k, v in config.PROVIDERS.items()},
            "plan_problems": config.PLAN_PROBLEMS + __import__("mode_plans").PLAN_PROBLEMS,
            "python": sys.version.split()[0],
            "keys": {k: v.slots() for k, v in config.PROVIDERS.items()},
            "voice": {"gemini": bool(config.PROVIDERS["gemini"].api_key), "groq_english": bool(config.PROVIDERS["groq"].api_key)},
            "controller": {"active": bool(getattr(config, "CONTROLLER_CONFIG_ACTIVE", False)),
                           "source": _controller_state.get("source", "bundled")},
        }
    )


def diagnose() -> str:
    """One cheap GET /models per provider that has a key: checks key, network, TLS and that our model IDs exist."""
    import httpx

    import config

    lines = []
    stats = {"keys_configured": 0, "models_configured": 0, "models_available": 0}
    for name, prov in config.PROVIDERS.items():
        slots = prov.slots()
        if not slots:
            cf_parts = [config.slot_env(n, s) for s in range(1, config.KEY_SLOTS + 1)
                        for n in ("CLOUDFLARE_API_TOKEN", "CLOUDFLARE_ACCOUNT_ID")]
            if name == "cloudflare" and any(os.environ.get(n) for n in cf_parts):
                lines.append("cloudflare: API token aur Account ID dono chahiye, ek abhi bhi missing hai")
            else:
                lines.append(f"{name}: key nahi hai")
            continue
        for slot in slots:
            stats["keys_configured"] += 1
            lines.append(_diagnose_key(httpx, config, name, prov, slot, len(slots) > 1 or slot > 1, stats))
    total = stats["models_configured"]
    available = stats["models_available"]
    message = f"{available} of {total} configured models available" if total else "No configured models were checked"
    result = {"type": "text", "text": _scrub("**Connection test**\n\n" + "\n".join("- " + ln for ln in lines)),
              **stats, "message": message}
    return json.dumps(result)


def _diagnose_key(httpx, config, name: str, prov, slot: int, numbered: bool, stats: dict | None = None) -> str:
    """One GET /models with one key slot. `numbered`: say which key ("groq key 2") when the provider has several."""
    who = f"{name} key {slot}" if numbered else name
    ours = [m for m in config.REGISTRY.values() if m.provider == name]
    if stats is not None:
        stats["models_configured"] += len(ours)
    try:
        key = prov.key(slot)
        headers = {"Authorization": f"Bearer {key}"} if key else {}
        if name in getattr(config, "OWN_QWEN_PROVIDERS", ()):
            headers["Bypass-Tunnel-Reminder"] = "1"
        r = httpx.get(
            f"{prov.url_for(slot)}/models", headers=headers, timeout=20, follow_redirects=False
        )
    except Exception as e:  # network, DNS, TLS
        return f"{who}: NETWORK FAIL {type(e).__name__}: {str(e)[:120]}"
    if r.status_code in (401, 403):
        return f"{who}: key reject hui (HTTP {r.status_code})"
    if name == "cloudflare" and r.status_code in (404, 405):
        return f"{who}: model list nahi deta, isliye key/ID ka pata pehle asli jawab me chalega"
    if r.status_code != 200:
        return f"{who}: HTTP {r.status_code} {r.text[:80]}"
    try:
        ids = {str(m.get("id", "")).removeprefix("models/") for m in r.json().get("data", [])}
    except Exception:
        return f"{who}: OK (HTTP 200), par model list padh nahi paya"
    missing = [m.model for m in ours if m.model not in ids]
    if stats is not None:
        stats["models_available"] += len(ours) - len(missing)
    line = f"{who}: key OK, {len(ours) - len(missing)}/{len(ours)} configured models mile"
    if missing:
        hints = []
        for mid in missing:
            tail = mid.split("/")[-1].removesuffix(":free")
            close = sorted(i for i in ids if tail and tail.lower() in i.lower())[:2]
            hints.append(mid + (f" (shayad: {', '.join(close)})" if close else ""))
        line += ". Nahi mile: " + ", ".join(hints)
    return line


async def _run(body: dict, progress):
    import chat_adapter
    import config

    config.PROGRESS.set(progress)
    return await chat_adapter.handle(body)


# Stop in the app must stop the model calls, not only hide the answer: tokens are spent per call.
_running: dict = {}  # request id -> (event loop, main task)
_early_cancel = collections.deque(maxlen=64)  # Stop arrived before the request had registered itself
_finished = collections.deque(maxlen=128)  # recently completed IDs; stale Stop must not cancel a later request
_cancel_lock = threading.Lock()


def _run_cancellable(make_coro, timeout: float | None, request_id):
    """Run with an optional deadline; cancel(request_id) still stops unlimited content turns.
    Cancelling the main task cancels everything under it: gather children, httpx requests, backoff sleeps."""
    request_id = str(request_id) if request_id else None

    async def main():
        registered = False
        if request_id:
            with _cancel_lock:
                if request_id in _early_cancel:
                    _early_cancel.remove(request_id)
                    raise asyncio.CancelledError()
                if request_id in _running:
                    # A duplicate native request must not overwrite the first task in _running; otherwise Stop
                    # would cancel whichever task registered last and the first task's cleanup could remove it.
                    raise asyncio.CancelledError()
                try:
                    _finished.remove(request_id)
                except ValueError:
                    pass
                _running[request_id] = (asyncio.get_running_loop(), asyncio.current_task())
                registered = True
        try:
            return await asyncio.wait_for(make_coro(), timeout=timeout)
        finally:
            if request_id and registered:
                with _cancel_lock:
                    current = _running.get(request_id)
                    if current is not None and current[1] is asyncio.current_task():
                        _running.pop(request_id, None)
                        _finished.append(request_id)

    return asyncio.run(main())


def cancel(request_id: str) -> bool:
    """Kotlin calls this when the user taps Stop (or a native timeout fires).
    True = a running request was told to stop. False = nothing running under this id (yet); a request that
    starts later with the same id is refused."""
    request_id = str(request_id)
    with _cancel_lock:
        item = _running.get(request_id)
        if item is None:
            if request_id in _finished:
                return False
            if request_id not in _early_cancel:
                _early_cancel.append(request_id)
            return False
    loop, task = item
    if task.done() or task.cancelling():
        return True
    try:
        loop.call_soon_threadsafe(task.cancel)
    except RuntimeError:  # the loop closed a moment ago: the request had just finished
        return False
    return True


def handle(request_json: str, progress=None, request_id=None, phone_bridge=None) -> str:
    """UI request JSON in, reply JSON (object or list) out. Never raises, never logs keys.
    `progress` is an optional Java Consumer<String> (stage text for the UI).
    `request_id` lets cancel() stop this request while it runs."""
    import config

    try:
        body = json.loads(request_json)
        if not isinstance(body, dict):
            raise ValueError("request must be an object")
    except ValueError:
        return _text("Request samajh nahi aaya.")

    if "phone_control" in body:
        # Native authority is injected for this request only, never accepted from JSON or HTTP.
        if phone_bridge is None:
            return json.dumps({"ok": False, "type": "text", "status": "local_only",
                               "text": "Phone control requires an active Android session."})
        import phone_agent
        native = phone_bridge.apply if hasattr(phone_bridge, "apply") else phone_bridge
        cb = (lambda message: progress.accept(message)) if progress is not None else None
        limit = min(301.0, config.mode_timeout("standard"))
        try:
            return json.dumps(_run_cancellable(lambda: phone_agent.handle(body, native, cb), limit, request_id))
        except asyncio.CancelledError:
            return json.dumps({"ok": False, "type": "text", "status": "cancelled", "text": "Phone control stopped."})
        except asyncio.TimeoutError:
            return json.dumps({"ok": False, "type": "text", "status": "timeout",
                               "text": "Phone control timed out. Check the editor before continuing."})
        except Exception as exc:
            return json.dumps({"ok": False, "type": "text", "status": "unavailable",
                               "text": _scrub(f"Phone control error ({type(exc).__name__}).")})

    open_request = body.get("open_models")
    if (isinstance(body.get("offline_search"), dict) or body.get("mode") == "offline"
            or (isinstance(open_request, dict) and open_request.get("backend", "offline") == "offline")):
        return json.dumps({"ok": False, "code": "offline_removed", "status": "unavailable", "sources": [],
                           "error": "Offline model mode has been removed. Choose an API model in Standard chat.",
                           "type": "text", "text": "Offline model mode hata diya hai. Standard mein API model select karo."})

    if body.get("diagnose"):
        return diagnose()

    if isinstance(body.get("lesson"), dict):  # plain file work: needs no API key
        return lessons(json.dumps(body["lesson"]))
    if isinstance(body.get("site"), dict):  # Website Builder: local ops need no key; model ops use its own route
        import site_builder
        op = body["site"]
        if not site_builder.is_model_op(op):
            return json.dumps(site_builder.handle_local(op))
        if not any(v.api_key for v in config.PROVIDERS.values()):
            return json.dumps({"ok": False, "code": "no_keys", "error": "No Website model is configured. Add or enable one in Controller > Keys & settings."})
        site_progress = (lambda message: progress.accept(message)) if progress is not None else None
        budget_kind = "callBudgetSeconds" if op.get("op") == "plan" else "generationSeconds"
        budget_default = site_builder.CALL_BUDGET_S if op.get("op") == "plan" else site_builder.GENERATION_BUDGET_S
        # The native guard covers cleanup/storage too, but must not preempt the owner's Website budget.
        limit = max(float(os.getenv("ANDROID_SITE_TIMEOUT_S", "900")),
                    config.website_timeout(budget_kind, budget_default) + 30)
        try:
            return json.dumps(_run_cancellable(lambda: site_builder.handle_model(op, on_progress=site_progress), limit, request_id))
        except asyncio.CancelledError:
            return json.dumps({"ok": False, "code": "cancelled", "error": "Stopped. Your project was not changed."})
        except asyncio.TimeoutError:
            return json.dumps({"ok": False, "code": "timeout", "error": "Timed out. Your project was not changed."})
        except Exception as e:
            return json.dumps({"ok": False, "code": "engine", "error": _scrub(f"{type(e).__name__}: {e}")[:200]})
    if isinstance(body.get("tts"), dict):  # natural voice: own short timeout, never the long chat path
        import voice
        try:
            return json.dumps(_run_cancellable(lambda: voice.handle(body["tts"]), 75, request_id))
        except asyncio.CancelledError:
            return json.dumps({"type": "error", "error": "cancelled"})
        except Exception as e:
            return json.dumps({"type": "error", "error": _scrub(f"{type(e).__name__}: {e}")[:300]})

    # Read-only source status/search work without generic provider keys. Review is a
    # bounded foreground operation; cancellation reaches both strict owner-Qwen calls.
    if isinstance(body.get("source_review"), dict):
        import source_review
        try:
            limit = float(os.getenv("ANDROID_SOURCE_REVIEW_TIMEOUT_S", "180"))
            return json.dumps(_run_cancellable(
                lambda: source_review.handle(body["source_review"]), limit, request_id
            ))
        except asyncio.CancelledError:
            return json.dumps({"ok": False, "status": "cancelled", "auditComplete": False,
                               "error": "Source review stopped; coverage remains resumable."})
        except asyncio.TimeoutError:
            return json.dumps({"ok": False, "status": "timeout", "auditComplete": False,
                               "error": "Source review timed out; no full audit was claimed."})
        except Exception as e:
            return json.dumps({"ok": False, "status": "unavailable", "auditComplete": False,
                               "error": _scrub(f"{type(e).__name__}: {e}")[:240]})

    # Media generation is a separate NVIDIA endpoint; it never enters config/chat_adapter model routing.
    if isinstance(body.get("media"), dict):
        import nvidia_media
        try:
            if progress is not None:
                progress.accept("NVIDIA media generate kar raha hai…")
            limit = float(os.getenv("ANDROID_MEDIA_TIMEOUT_S", "780"))
            return json.dumps(_run_cancellable(lambda: nvidia_media.generate(body["media"]), limit, request_id))
        except asyncio.CancelledError:
            return _text("Generation rok di gayi.")
        except asyncio.TimeoutError:
            return _text("NVIDIA generation timeout ho gayi. Duplicate request apne aap nahi bheji; prompt ko manually dobara try karo.")
        except nvidia_media.MediaError as e:
            return _text(str(e))
        except Exception as e:
            return _text(f"Media engine error ({type(e).__name__}): {_scrub(str(e))[:220]}")

    # Offline in-app commands and read-only self-knowledge must work even with zero model keys.
    import chat_adapter
    brief = body.get("briefing")
    night = isinstance(brief, dict) and not brief.get("followup")  # the night briefing never goes to the action parser
    local = None if night else chat_adapter.local_response(body)
    if local is not None:
        return json.dumps(local)
    if night and not config.PROVIDERS["groq"].api_key:
        return _text("Raat ki briefing sirf Groq se chalti hai. **Settings > API keys** me kam se kam ek Groq key daalo.")
    default_label = next(iter(config.STANDARD_CHAIN_LABELS), "")
    selected = body.get("main_model", default_label)
    owner_chat = (body.get("mode", "standard") == "standard" and isinstance(selected, str)
                  and selected in config.OWN_QWEN_LABELS)
    if (not body.get("ping") and not isinstance(body.get("main_models"), dict) and not owner_chat
            and not any(v.api_key for v in config.PROVIDERS.values())):
        return _text("Is route ke liye API key set nahi hai. Controller > Keys & settings mein selected provider configure karo.")

    cb = (lambda m: progress.accept(m)) if progress is not None else None
    content_chat = (body.get("mode", "standard") == "standard" and isinstance(selected, str)
                    and selected in {"kimi-k3.1-pro", "gemini-3.8-flash"})
    limit = None if content_chat else float(os.getenv("ANDROID_TIMEOUT_S", "10000"))
    try:
        return json.dumps(_run_cancellable(lambda: _run(body, cb), limit, request_id))
    except asyncio.CancelledError:
        return _text("Rok diya gaya.")
    except asyncio.TimeoutError:
        if limit is None:
            return _text("Provider/network ne request rok di. App content-agent response timer nahi lagata.")
        return _text(
            f"{int(limit)} second me jawab nahi aaya, isliye rok diya. Models ya network bahut slow hain. "
            "Settings > API keys > **Test connection** chalao, wahan se pata chalega ki key, network ya model ID me kya galat hai."
        )
    except RuntimeError as e:
        return _text(f"Models se jawab nahi mila: {e}")
    except Exception as e:  # keep the app alive whatever a provider does (keys are scrubbed by _text)
        return _text(f"Engine error ({type(e).__name__}): {str(e)[:300]}")
