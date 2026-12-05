"""Validated, data-only adapter for the ADARSH controller wire contract v1.

This module deliberately does not import config.py at module load time. Android calls
apply_files() from android_entry.init() after private paths are set, so the configuration
is applied before other engine/routing modules import their defaults.
"""
from __future__ import annotations

import copy
import json
import os
import hashlib
import re
import tempfile
import threading
from dataclasses import replace
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlsplit

SCHEMA_VERSION = 1
MAX_CONFIG_BYTES = 256 * 1024
MAX_MODEL_ID = 128
MAX_CONFIG_AGE_SECONDS = 30 * 86400
MODEL_ID_RE = re.compile(r"^[A-Za-z0-9@][A-Za-z0-9._:/@+-]{0,127}$")
LABEL_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,79}$")
PROVIDERS = {
    "groq": "api.groq.com",
    "openrouter": "openrouter.ai",
    "gemini": "generativelanguage.googleapis.com",
    "nvidia": "integrate.api.nvidia.com",
    "cloudflare": "api.cloudflare.com",
    # Owner-configured portable server. This key is optional in legacy v1 documents.
    "open_models_server": None,
}
# Compatibility-only projection for documents generated from the local app
# registry. These rows are accepted and later replaced with fixed local
# definitions; they do not add Controller providers or credential fields.
APP_OWNED_MODELS = {
    "own-qwen27": ("qwen27", "qwen3.8:27b-ud-q5-xl"),
    "own-qwen35": ("qwen35", "qwen3.6:35b-a3b"),
}
APP_OWNED_EXTRA_KEYS = {"primary", "catalog_name"}
CORE = {"groq", "openrouter", "gemini"}
MODES = {"standard", "verified", "physics", "math", "business", "coding"}
DEFAULT_MODE_TIMEOUTS = {"standard": 300, "verified": 480, "physics": 480, "math": 480, "business": 480, "coding": 480}
DEFAULT_MODEL_TIMEOUT_SECONDS = 301
DEFAULT_WEBSITE_TIMEOUTS = {"callSeconds": 240, "callBudgetSeconds": 420, "generationSeconds": 7200}
MIN_TIMEOUT_SECONDS = 5
MAX_TIMEOUT_SECONDS = 3600
WEBSITE_TEAM_ROUTES = {"2d": "feature:website2d", "3d": "feature:website3d"}
WEBSITE_TEAM_SIZES = {"2d": 4, "3d": 7}
DEFAULT_WEBSITE_TEAMS = {
    "2d": ("kimi-k3.1-pro", "laguna-xs-2.1", "glm-5.3-flash", "nemotron-ultra"),
    "3d": ("kimi-k3.1-pro", "laguna-xs-2.1", "glm-5.3-flash", "nemotron-ultra",
           "nemotron-super-vl", "nemotron-lightning", "nemotron-nano-omni"),
}
FEATURE_ROUTES = {"website", "website2d", "website3d"}
DEFAULT_WEBSITE_ROUTE = ("glm-5.3-flash", "gemini-3.8-flash", "nemotron-ultra", "gpt-oss-20b", "laguna-xs-2.1")
ROLE_NAMES = {
    "architect", "theorist", "empiricist", "specialist", "pattern", "skeptic", "debater",
    "judge", "method", "evidence", "refiner", "verifier", "falsifier1", "falsifier2", "falsifier3",
}
UTILITY_NAMES = {
    "quick", "auditor", "master_writer", "master_auditor", "classifier", "stripper",
    "verifier", "judge", "synthesizer", "guard_llm",
}
QUALITY_ENUMS = {
    "truthLevel": {"strict", "balanced", "creative"},
    "factCheck": {"off", "auto", "always"},
}
QUALITY_BOOLEANS = {"builtInWebSearch", "audit", "ground", "research", "review", "debate", "standardOtherProviders", "standardNoFallback"}
EXTRA_ENUMS = {
    "reasoning_effort": {"low", "medium", "high"},
    "reasoning_format": {"hidden", "raw", "parsed"},
}

_lock = threading.RLock()
_base_config: dict[str, Any] | None = None
_base_plans: dict[str, Any] | None = None
_last_revision: int | None = None
# provider -> enabled substitute labels (most-routed first) for the document being applied
_substitutes: dict[str, list[str]] = {}


class ControllerConfigError(ValueError):
    """A remote document is invalid or violates a bundled routing invariant."""


def _object(value: Any, where: str) -> dict:
    if not isinstance(value, dict):
        raise ControllerConfigError(f"{where} must be an object")
    return value


def _keys(value: dict, allowed: set[str], where: str) -> None:
    extra = set(value) - allowed
    if extra:
        raise ControllerConfigError(f"{where} has unsupported fields")


def _text(value: Any, where: str, max_len: int, *, allow_empty: bool = False) -> str:
    if not isinstance(value, str) or len(value) > max_len or (not allow_empty and not value.strip()):
        raise ControllerConfigError(f"{where} must be a string of at most {max_len} characters")
    if any(ord(c) < 32 or ord(c) == 127 for c in value):
        raise ControllerConfigError(f"{where} contains control characters")
    return value


def _endpoint(provider: str, value: Any) -> str:
    raw = _text(value, f"providers.{provider}.base_url", 500)
    if raw != raw.strip() or any(c.isspace() for c in raw) or "%" in raw or "?" in raw or "#" in raw or "\\" in raw:
        raise ControllerConfigError("provider endpoint contains a forbidden URL component")
    if provider == "open_models_server":
        try:
            parts = urlsplit(raw)
            hostname = parts.hostname
            port = parts.port
        except ValueError as exc:
            raise ControllerConfigError("provider endpoint URL is malformed") from exc
        if (parts.scheme not in {"http", "https"} or not parts.netloc or not hostname
                or parts.username is not None or parts.password is not None
                or parts.query or parts.fragment or (port is not None and not 1 <= port <= 65535)):
            raise ControllerConfigError("Laptop / self-hosted endpoint must use HTTP(S) without credentials, query, or fragment")
        if not re.fullmatch(r"(?:[A-Za-z0-9.-]+|\[[0-9A-Fa-f:.]+\])(?::[0-9]{1,5})?", parts.netloc):
            raise ControllerConfigError("provider endpoint host is ambiguous")
        host = hostname.lower()
        if host.startswith(".") or host.endswith(".") or ".." in host:
            raise ControllerConfigError("provider endpoint host is invalid")
        if parts.scheme == "http" and host not in {"localhost", "127.0.0.1", "::1"}:
            raise ControllerConfigError("HTTP self-hosted endpoints are limited to localhost loopback")
        decoded_path = unquote(parts.path)
        if any(piece in (".", "..") for piece in decoded_path.split("/")) or "%2f" in parts.path.lower() or "%5c" in parts.path.lower():
            raise ControllerConfigError("provider endpoint path traversal is forbidden")
        if re.search(r"(?:^|/)chat/completions/?$", decoded_path, re.IGNORECASE):
            raise ControllerConfigError("base_url must not include /chat/completions")
        return raw.rstrip("/")
    try:
        parts = urlsplit(raw)
        decoded_path = unquote(parts.path)
        # Accessing .port also catches malformed port syntax; any explicit port is forbidden.
        explicit_port = parts.port is not None
    except ValueError as exc:
        raise ControllerConfigError("provider endpoint URL is malformed") from exc
    if (parts.scheme != "https" or parts.netloc.lower() != PROVIDERS[provider] or parts.hostname != PROVIDERS[provider]
            or parts.username is not None or parts.password is not None or explicit_port
            or parts.query or parts.fragment):
        raise ControllerConfigError("provider endpoint must use its fixed HTTPS host without credentials, port, query, or fragment")
    segments = decoded_path.split("/")
    if any(piece in (".", "..") for piece in segments) or "%2f" in parts.path.lower() or "%5c" in parts.path.lower():
        raise ControllerConfigError("provider endpoint path traversal is forbidden")
    if re.search(r"(?:^|/)chat/completions/?$", decoded_path, re.IGNORECASE):
        raise ControllerConfigError("base_url must not include /chat/completions")
    if provider == "cloudflare":
        if raw.count("{CLOUDFLARE_ACCOUNT_ID}") != 1 or "{" in raw.replace("{CLOUDFLARE_ACCOUNT_ID}", "") or "}" in raw.replace("{CLOUDFLARE_ACCOUNT_ID}", ""):
            raise ControllerConfigError("Cloudflare endpoint must contain only the account-id placeholder")
        if "/accounts/{CLOUDFLARE_ACCOUNT_ID}/" not in raw:
            raise ControllerConfigError("Cloudflare endpoint must keep the local account-id placeholder in its path")
    elif "{" in raw or "}" in raw:
        raise ControllerConfigError("provider endpoint placeholders are unsupported")
    return raw.rstrip("/")


def route_keys() -> set[str]:
    return {f"mode:{mode}:{role}" for mode in MODES for role in ROLE_NAMES} | {
        f"utility:{name}" for name in UTILITY_NAMES
    } | {f"feature:{name}" for name in FEATURE_ROUTES}


def validate_document(document: Any) -> dict:
    """Validate the wire schema and URL/model constraints without importing engine modules."""
    doc = _object(document, "config")
    _keys(doc, {"schema_version", "revision", "issued_at", "rollback_of", "providers", "models", "routes", "quality", "limits", "timeouts"}, "config")
    if type(doc.get("schema_version")) is not int or doc["schema_version"] != SCHEMA_VERSION:
        raise ControllerConfigError("unsupported schema_version")
    if "revision" in doc and (type(doc["revision"]) is not int or doc["revision"] < 1):
        raise ControllerConfigError("invalid revision")
    if "rollback_of" in doc and (type(doc["rollback_of"]) is not int or doc["rollback_of"] < 1):
        raise ControllerConfigError("invalid rollback marker")
    if "issued_at" in doc:
        _text(doc["issued_at"], "issued_at", 40)
        try: __import__("datetime").datetime.fromisoformat(doc["issued_at"].replace("Z", "+00:00"))
        except ValueError as exc: raise ControllerConfigError("invalid issued_at") from exc
    if type(doc.get("schema_version")) is not int or doc["schema_version"] != SCHEMA_VERSION:
        raise ControllerConfigError("unsupported schema_version")

    raw_providers = _object(doc.get("providers"), "providers")
    _keys(raw_providers, set(PROVIDERS), "providers")
    providers = {}
    for provider, raw in raw_providers.items():
        row = _object(raw, f"providers.{provider}")
        _keys(row, {"base_url"}, f"providers.{provider}")
        if "base_url" not in row:
            raise ControllerConfigError(f"providers.{provider}.base_url is required")
        providers[provider] = {"base_url": _endpoint(provider, row["base_url"])}

    rows = doc.get("models")
    if not isinstance(rows, list) or len(rows) > 100:
        raise ControllerConfigError("models must be an array of at most 100 entries")
    models, labels = [], set()
    for i, raw in enumerate(rows):
        row = _object(raw, f"models[{i}]")
        _keys(row, {"label", "provider", "model", "enabled", "extra"}, f"models[{i}]")
        if not {"label", "provider", "model", "enabled"}.issubset(row):
            raise ControllerConfigError(f"models[{i}] is missing a required field")
        label = _text(row["label"], f"models[{i}].label", 80)
        if not LABEL_RE.fullmatch(label):
            raise ControllerConfigError("model labels may contain only letters, digits, dot, underscore, and hyphen")
        if label in labels:
            raise ControllerConfigError("model labels must be unique")
        labels.add(label)
        provider = row["provider"]
        model = _text(row["model"], f"models[{i}].model", MAX_MODEL_ID)
        if label in APP_OWNED_MODELS and (provider, model) != APP_OWNED_MODELS[label]:
            raise ControllerConfigError(f"models[{i}] app-owned provider/model is immutable")
        if label not in APP_OWNED_MODELS and (not isinstance(provider, str) or provider not in PROVIDERS):
            raise ControllerConfigError(f"models[{i}].provider is unsupported")
        if not MODEL_ID_RE.fullmatch(model):
            raise ControllerConfigError("model IDs cannot contain whitespace")
        if type(row["enabled"]) is not bool:
            raise ControllerConfigError(f"models[{i}].enabled must be boolean")
        extra = row.get("extra", {})
        extra = _object(extra, f"models[{i}].extra")
        allowed_extra = set(EXTRA_ENUMS) | (APP_OWNED_EXTRA_KEYS if label in APP_OWNED_MODELS else set())
        _keys(extra, allowed_extra, f"models[{i}].extra")
        for key, allowed in EXTRA_ENUMS.items():
            if key in extra and extra[key] not in allowed:
                raise ControllerConfigError(f"models[{i}].extra.{key} is unsupported")
        models.append({"label": label, "provider": provider, "model": model,
                       "enabled": row["enabled"],
                       "extra": {key: value for key, value in extra.items() if key in EXTRA_ENUMS}})

    raw_routes = _object(doc.get("routes"), "routes")
    _keys(raw_routes, route_keys(), "routes")
    routes = {}
    for key, value in raw_routes.items():
        if not isinstance(value, list) or not 1 <= len(value) <= 10:
            raise ControllerConfigError(f"route {key} must contain 1..10 model labels")
        if any(not isinstance(label, str) or label not in labels for label in value):
            # A route may reference bundled labels not repeated in models; resolve them at runtime.
            if any(not isinstance(label, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,79}", label) for label in value):
                raise ControllerConfigError(f"route {key} contains an invalid label")
        if len(set(value)) != len(value):
            raise ControllerConfigError(f"route {key} repeats a model label")
        team = next((name for name, route_key in WEBSITE_TEAM_ROUTES.items() if route_key == key), None)
        if team is not None:
            if len(value) != WEBSITE_TEAM_SIZES[team]:
                raise ControllerConfigError(f"route {key} must contain exactly {WEBSITE_TEAM_SIZES[team]} distinct enabled models")
            enabled = {row["label"] for row in models if row["enabled"]}
            if any(label not in labels or label not in enabled for label in value):
                raise ControllerConfigError(f"route {key} must reference existing enabled model labels")
            by_label = {row["label"]: row for row in models}
            identities = [(by_label[label]["provider"], by_label[label]["model"]) for label in value]
            if len(set(identities)) != len(identities):
                raise ControllerConfigError(f"route {key} must use distinct provider/model identities")
        routes[key] = list(value)

    quality = _object(doc.get("quality"), "quality")
    _keys(quality, set(QUALITY_ENUMS) | QUALITY_BOOLEANS, "quality")
    for key, value in quality.items():
        if key in QUALITY_ENUMS and value not in QUALITY_ENUMS[key]:
            raise ControllerConfigError(f"quality.{key} is unsupported")
        if key in QUALITY_BOOLEANS and type(value) is not bool:
            raise ControllerConfigError(f"quality.{key} must be boolean")

    raw_limits = _object(doc.get("limits"), "limits")
    _keys(raw_limits, set(PROVIDERS), "limits")
    limits = {}
    for provider, raw in raw_limits.items():
        row = _object(raw, f"limits.{provider}")
        _keys(row, {"daily_tokens", "daily_requests"}, f"limits.{provider}")
        clean = {}
        for key, value in row.items():
            if type(value) is not int or value < 0 or value > 10**12:
                raise ControllerConfigError(f"limits.{provider}.{key} must be a bounded non-negative integer")
            clean[key] = value
        limits[provider] = clean

    raw_timeouts = _object(doc.get("timeouts", {}), "timeouts")
    _keys(raw_timeouts, {"modes", "modelDefaultSeconds", "models", "website"}, "timeouts")
    raw_modes = _object(raw_timeouts.get("modes", {}), "timeouts.modes")
    _keys(raw_modes, MODES, "timeouts.modes")
    mode_timeouts = {}
    for mode, default in DEFAULT_MODE_TIMEOUTS.items():
        value = raw_modes.get(mode, default)
        if type(value) is not int or not MIN_TIMEOUT_SECONDS <= value <= MAX_TIMEOUT_SECONDS:
            raise ControllerConfigError(f"timeouts.modes.{mode} must be an integer from {MIN_TIMEOUT_SECONDS} to {MAX_TIMEOUT_SECONDS}")
        mode_timeouts[mode] = value
    model_default = raw_timeouts.get("modelDefaultSeconds", DEFAULT_MODEL_TIMEOUT_SECONDS)
    if type(model_default) is not int or not MIN_TIMEOUT_SECONDS <= model_default <= MAX_TIMEOUT_SECONDS:
        raise ControllerConfigError(f"timeouts.modelDefaultSeconds must be an integer from {MIN_TIMEOUT_SECONDS} to {MAX_TIMEOUT_SECONDS}")
    raw_model_timeouts = _object(raw_timeouts.get("models", {}), "timeouts.models")
    if len(raw_model_timeouts) > 100:
        raise ControllerConfigError("timeouts.models may contain at most 100 model labels")
    model_timeouts = {}
    for label, value in raw_model_timeouts.items():
        if label not in labels or type(value) is not int or not MIN_TIMEOUT_SECONDS <= value <= MAX_TIMEOUT_SECONDS:
            raise ControllerConfigError("timeouts.models must map existing model labels to bounded integer seconds")
        model_timeouts[label] = value
    raw_website_timeouts = _object(raw_timeouts.get("website", {}), "timeouts.website")
    _keys(raw_website_timeouts, set(DEFAULT_WEBSITE_TIMEOUTS), "timeouts.website")
    website_timeouts = {}
    for kind, default in DEFAULT_WEBSITE_TIMEOUTS.items():
        value = raw_website_timeouts.get(kind, default)
        max_seconds = 7200 if kind == "generationSeconds" else MAX_TIMEOUT_SECONDS
        if type(value) is not int or not MIN_TIMEOUT_SECONDS <= value <= max_seconds:
            raise ControllerConfigError(f"timeouts.website.{kind} must be an integer from {MIN_TIMEOUT_SECONDS} to {max_seconds}")
        website_timeouts[kind] = value
    timeouts = {"modes": mode_timeouts, "modelDefaultSeconds": model_default, "models": model_timeouts,
                "website": website_timeouts}

    return {"schema_version": SCHEMA_VERSION, **({"revision": doc["revision"]} if "revision" in doc else {}), **({"issued_at": doc["issued_at"]} if "issued_at" in doc else {}), **({"rollback_of": doc["rollback_of"]} if "rollback_of" in doc else {}), "providers": providers, "models": models,
            "routes": routes, "quality": dict(quality), "limits": limits, "timeouts": timeouts}


def _capture_base():
    global _base_config, _base_plans
    if _base_config is not None:
        return
    import config
    import mode_plans

    names = (
        "PANEL", "DEBATERS", "CLASSIFIER", "GUARD", "GUARD_LLM", "STRIPPER", "VERIFIER", "JUDGE",
        "SYNTHESIZER", "QUICK", "AUDITOR", "MASTER_WRITER", "MASTER_AUDITOR", "ARCHITECT", "THEORIST",
        "EMPIRICIST", "SPECIALISTS", "SKEPTIC", "DEBATER", "METHOD_REVIEWER", "EVIDENCE_REVIEWER", "REFINER",
        "WEBSITE_BUILDER", "WEBSITE_TEAMS", "WEBSITE_TIMEOUTS", "AUDIT_ENABLED", "GROUND_ENABLED", "REVIEW_ENABLED", "DEBATE_ENABLED", "RESEARCH_ENABLED",
    )
    _base_config = {"providers": dict(config.PROVIDERS), "registry": dict(config.REGISTRY),
                    "values": {name: getattr(config, name) for name in names},
                    "plan_constants": {name: getattr(mode_plans, name) for name in MODES if hasattr(mode_plans, name)},
                    "plan_aliases": dict(mode_plans.ALIASES)}
    _base_plans = dict(mode_plans.PLANS)


def _reset_bundled():
    import config
    import mode_plans

    _capture_base()
    config.PROVIDERS.clear()
    config.PROVIDERS.update(_base_config["providers"])
    config.REGISTRY.clear()
    config.REGISTRY.update(_base_config["registry"])
    for name, value in _base_config["values"].items():
        setattr(config, name, value)
    config.WEBSITE_TIMEOUTS = dict(_base_config["values"]["WEBSITE_TIMEOUTS"])
    mode_plans.PLANS.clear()
    mode_plans.PLANS.update(_base_plans)
    for name, value in _base_config["plan_constants"].items():
        setattr(mode_plans, name, value)
    mode_plans.ALIASES.clear()
    mode_plans.ALIASES.update(_base_config["plan_aliases"])
    config.STANDARD_CHAIN_LABELS = tuple(config.OWN_QWEN_LABELS[:1])
    config.STANDARD_OTHER_PROVIDERS = True
    config.STANDARD_NO_FALLBACK = True
    config.REMOTE_QUALITY = {}
    config.REMOTE_LIMITS = {}
    config.REMOTE_MODEL_EXTRAS = {}
    config.REMOTE_MODE_TIMEOUTS = {}
    config.REMOTE_MODEL_TIMEOUTS = {}
    config.REMOTE_MODEL_TIMEOUT_DEFAULT_S = None
    config.CONTROLLER_CONFIG_ACTIVE = False
    config.DISABLED_LABELS = frozenset()
    config.DISABLED_SUBSTITUTES = {}
    config.PLAN_PROBLEMS = config.validate_plan()
    mode_plans.PLAN_PROBLEMS = mode_plans.validate()


def _build_substitutes(doc: dict, disabled: set[str]) -> dict[str, list[str]]:
    """Enabled replacement candidates per provider, most-routed first (routes = models the owner trusts)."""
    import config

    guard_only = {getattr(config, "GUARD").label, *getattr(config, "GUARD").fallbacks}
    uses: dict[str, int] = {}
    for labels in doc["routes"].values():
        for label in labels:
            uses[label] = uses.get(label, 0) + 1
    order = {row["label"]: i for i, row in enumerate(doc["models"])}
    pool: dict[str, list[str]] = {}
    for label, spec in config.REGISTRY.items():
        # App-owned Qwen routes are fixed primaries, not Controller repair
        # candidates. A legacy route must not migrate to them silently.
        if label in disabled or label in guard_only or label in getattr(config, "OWN_QWEN_LABELS", ()):
            continue
        pool.setdefault(spec.provider, []).append(label)
    for provider in pool:
        pool[provider].sort(key=lambda label: (-uses.get(label, 0), order.get(label, 10**6)))
    return pool


def _repair(labels: list[str], disabled: set[str]) -> list[str]:
    """Drop disabled/deleted labels, then restore the fallback rules with enabled substitutes.

    A disabled model must never be called, and disabling it must not make the phone reject the whole
    document (that silently kept the old revision, so the disabled model kept running)."""
    import config

    active: list[str] = []
    for label in labels:
        if label not in disabled and label in config.REGISTRY and label not in active:
            active.append(label)
    covered = {config.REGISTRY[label].provider for label in active}
    for provider in sorted(CORE):
        if provider in covered:
            continue
        substitute = next((label for label in _substitutes.get(provider, []) if label not in active), None)
        if substitute is not None:
            active.append(substitute)
            covered.add(provider)
    if len(active) > 1:
        first = config.REGISTRY[active[0]].provider
        if config.REGISTRY[active[1]].provider == first:
            other = next((i for i in range(2, len(active)) if config.REGISTRY[active[i]].provider != first), None)
            if other is not None:
                active.insert(1, active.pop(other))
    while len(active) > 10:
        for i in range(len(active) - 1, 1, -1):
            rest = active[:i] + active[i + 1:]
            if CORE <= {config.REGISTRY[label].provider for label in rest}:
                active.pop(i)
                break
        else:
            active = active[:10]
    return active


def _resolve_default(spec, disabled: set[str], *, strict: bool, route: str = "bundled", repair: bool = True):
    import config

    labels = [spec.label, *spec.fallbacks]
    if not repair:
        # GUARD = prompt-guard classifiers only; never back-fill it with chat models (guard.py has GUARD_LLM for that).
        active = [label for label in labels if label not in disabled and label in config.REGISTRY]
    elif strict or any(label in disabled or label not in config.REGISTRY for label in labels):
        active = _repair(labels, disabled)
    else:
        active = labels
    if not active:
        raise ControllerConfigError(f"disabled models leave a bundled route empty: {spec.label}")
    primary = replace(config.REGISTRY[active[0]], role=spec.role,
                      fallbacks=tuple(active[1:]))
    return primary


def _route_spec(base, labels: list[str], disabled: set[str], route: str):
    import config

    kept = [label for label in labels if label not in disabled and label in config.REGISTRY]
    if not kept:
        # Every model the owner picked for this route is off: refuse rather than guess a replacement.
        bad = [label for label in labels if label in disabled or label not in config.REGISTRY]
        raise ControllerConfigError(f"{route} has no enabled model left (disabled/missing: {', '.join(bad) or '(empty)'}); pick a replacement")
    active = _repair(kept, disabled)
    return replace(config.REGISTRY[active[0]], role=base.role, fallbacks=tuple(active[1:]))


def _check_chain(spec, name: str):
    import config

    chain = config.chain_of(spec)
    labels = [entry.label for entry in chain]
    if len(labels) > 10 or len(set(labels)) != len(labels):
        raise ControllerConfigError(f"{name} has duplicate labels or exceeds ten entries")
    missing = CORE - {entry.provider for entry in chain}
    if missing:
        raise ControllerConfigError(f"{name} would break bundled fallback coverage")
    if len(chain) > 1 and chain[1].provider == chain[0].provider:
        raise ControllerConfigError(f"{name} first fallback must use a different provider")


def _apply_document(doc: dict):
    global _substitutes
    import config
    import mode_plans

    _reset_bundled()
    disabled = set()
    # Once a remote document is accepted its model array is authoritative. Bundled models are not silently
    # unioned back in; omitted labels remain absent and every effective route must explicitly stop referencing them.
    bundled_registry = dict(config.REGISTRY)
    config.REGISTRY.clear()
    remote_extras = {}
    for row in doc["models"]:
        label = row["label"]
        previous = bundled_registry.get(label)
        role = previous.role if previous else ""
        if previous is None or dict(previous.extra) != row["extra"]:
            remote_extras[label] = dict(row["extra"])
        config.REGISTRY[label] = config.ModelSpec(label=label, provider=row["provider"], model=row["model"],
                                                  role=role, extra=dict(row["extra"]))
        if not row["enabled"] and label not in getattr(config, "OWN_QWEN_LABELS", ()):
            disabled.add(label)
    # The Controller model array is authoritative for legacy models, but it
    # cannot delete, rewrite, or redirect the app-owned Qwen entries.
    for label in getattr(config, "OWN_QWEN_LABELS", ()):
        config.REGISTRY[label] = config.OWN_QWEN_SPECS[label]
    _substitutes = _build_substitutes(doc, disabled)
    config.DISABLED_LABELS = frozenset(disabled)
    config.DISABLED_SUBSTITUTES = {provider: list(labels) for provider, labels in _substitutes.items()}

    for provider, row in doc["providers"].items():
        config.PROVIDERS[provider] = replace(
            config.PROVIDERS[provider],
            base_url=row["base_url"],
            **({"endpoint_configured": True} if provider == "open_models_server" else {}),
        )

    # Re-resolve all controller routes against the current registry. Effective defaults are exact bundled
    # chains; disabling one requires an explicit replacement for every affected route.
    routes = doc["routes"]
    utility_targets = {
        "quick": "QUICK", "auditor": "AUDITOR", "master_writer": "MASTER_WRITER", "master_auditor": "MASTER_AUDITOR",
        "classifier": "CLASSIFIER", "stripper": "STRIPPER", "verifier": "VERIFIER", "judge": "JUDGE",
        "synthesizer": "SYNTHESIZER", "guard_llm": "GUARD_LLM",
    }
    utility_by_target = {target: utility for utility, target in utility_targets.items()}
    # Legacy/non-controller bundles have no route key: safely filter disabled entries while preserving all invariants.
    for name in ("PANEL", "DEBATERS"):
        setattr(config, name, [_resolve_default(spec, disabled, strict=False, route=f"legacy:{name}") for spec in getattr(config, name)])
    scalar_names = ("CLASSIFIER", "GUARD", "GUARD_LLM", "STRIPPER", "VERIFIER", "JUDGE", "SYNTHESIZER", "QUICK",
                    "AUDITOR", "MASTER_WRITER", "MASTER_AUDITOR", "ARCHITECT", "THEORIST", "EMPIRICIST", "SKEPTIC",
                    "DEBATER", "METHOD_REVIEWER", "EVIDENCE_REVIEWER", "REFINER")
    for utility, target in utility_targets.items():
        key = f"utility:{utility}"
        if key in routes:
            base = _base_config["values"][target]
            spec = _route_spec(base, routes[key], disabled, key)
            _check_chain(spec, key)
            setattr(config, target, spec)
        else:
            setattr(config, target, _resolve_default(_base_config["values"][target], disabled, strict=True, route=key))
    for name in scalar_names:
        if name in utility_by_target:
            continue
        setattr(config, name, _resolve_default(getattr(config, name), disabled, strict=False, route=f"legacy:{name}",
                                               repair=name != "GUARD"))
    config.SPECIALISTS = {mode: _resolve_default(spec, disabled, strict=False, route=f"legacy:specialist:{mode}")
                          for mode, spec in config.SPECIALISTS.items()}

    # Standard's no-selection default is app-owned and independent of a
    # legacy Controller quality flag or utility:quick route. Explicit
    # main_model selections still resolve against the legacy registry.
    config.STANDARD_CHAIN_LABELS = tuple(config.OWN_QWEN_LABELS[:1])
    config.STANDARD_OTHER_PROVIDERS = True
    config.STANDARD_NO_FALLBACK = True

    plan_constants = {"standard": "STANDARD", "verified": "VERIFIED", "physics": "PHYSICS", "math": "MATH",
                      "business": "BUSINESS", "coding": "CODING"}
    rebuilt = {}
    for mode, plan in mode_plans.PLANS.items():
        chains = {}
        for role in mode_plans.ROLE_KEYS:
            key = f"mode:{mode}:{role}"
            if key in routes:
                chains[role] = _route_spec(plan.chains[role], routes[key], disabled, key)
            else:
                chains[role] = _resolve_default(plan.chains[role], disabled, strict=True, route=key)
        falsifiers = []
        for i, base in enumerate(plan.falsifiers, 1):
            key = f"mode:{mode}:falsifier{i}"
            if key in routes:
                falsifiers.append(_route_spec(base, routes[key], disabled, key))
            else:
                falsifiers.append(_resolve_default(base, disabled, strict=True, route=key))
        updated = replace(plan, chains=chains, falsifiers=falsifiers)
        for role, spec in updated.chains.items():
            _check_chain(spec, f"mode:{mode}:{role}")
        for i, spec in enumerate(updated.falsifiers, 1):
            _check_chain(spec, f"mode:{mode}:falsifier{i}")
        rebuilt[mode] = updated
        setattr(mode_plans, plan_constants[mode], updated)
    mode_plans.PLANS.clear()
    mode_plans.PLANS.update(rebuilt)

    website_key = "feature:website"
    website_base = _base_config["values"]["WEBSITE_BUILDER"]
    if website_key in routes:
        config.WEBSITE_BUILDER = _route_spec(website_base, routes[website_key], disabled, website_key)
    elif any(row["label"] == DEFAULT_WEBSITE_ROUTE[0] for row in doc["models"]):
        # Controller bundles use a distinct GLM registry label from legacy native bundles.
        # Reset/omission must run exactly the chain advertised by the Controller, not a repaired native chain.
        config.WEBSITE_BUILDER = _route_spec(website_base, list(DEFAULT_WEBSITE_ROUTE), disabled, website_key)
    else:
        config.WEBSITE_BUILDER = _resolve_default(website_base, disabled, strict=True, route=website_key)
    _check_chain(config.WEBSITE_BUILDER, website_key)

    # Team routes are exact role lists, not fallback chains. Old v1 documents may omit them;
    # in that case retain the bundled labels as-is so build preflight can report missing/disabled defaults.
    config.WEBSITE_TEAMS = {
        team: tuple(routes.get(route_key, DEFAULT_WEBSITE_TEAMS[team]))
        for team, route_key in WEBSITE_TEAM_ROUTES.items()
    }

    quality = doc["quality"]
    config.REMOTE_QUALITY = dict(quality)
    config.REMOTE_LIMITS = copy.deepcopy(doc["limits"])
    config.REMOTE_MODEL_EXTRAS = remote_extras
    config.REMOTE_MODE_TIMEOUTS = {key: float(value) for key, value in doc["timeouts"]["modes"].items()}
    config.REMOTE_MODEL_TIMEOUTS = {key: float(value) for key, value in doc["timeouts"]["models"].items()}
    config.REMOTE_MODEL_TIMEOUT_DEFAULT_S = float(doc["timeouts"]["modelDefaultSeconds"])
    config.WEBSITE_TIMEOUTS = {key: float(value) for key, value in doc["timeouts"]["website"].items()}
    flags = {"audit": "AUDIT_ENABLED", "ground": "GROUND_ENABLED", "research": "RESEARCH_ENABLED",
             "review": "REVIEW_ENABLED", "debate": "DEBATE_ENABLED"}
    for source, target in flags.items():
        if source in quality:
            setattr(config, target, quality[source])
    config.CONTROLLER_CONFIG_ACTIVE = True
    config.PLAN_PROBLEMS = config.validate_plan()
    mode_plans.PLAN_PROBLEMS = mode_plans.validate()
    if config.PLAN_PROBLEMS or mode_plans.PLAN_PROBLEMS:
        raise ControllerConfigError("validated config violates fallback-chain invariants")


def _read_candidate(path: str | None) -> tuple[dict | None, bytes | None, str | None]:
    if not path:
        return None, None, None
    try:
        with open(path, "rb") as stream:
            raw = stream.read(MAX_CONFIG_BYTES + 1)
        if not raw or len(raw) > MAX_CONFIG_BYTES:
            return None, None, "config document is empty or exceeds 256 KiB"
        parsed = json.loads(raw.decode("utf-8"))
        checked = validate_document(parsed)
        if checked.get("issued_at"):
            from datetime import datetime, timezone
            issued = datetime.fromisoformat(checked["issued_at"].replace("Z", "+00:00"))
            if (datetime.now(timezone.utc) - issued).total_seconds() > MAX_CONFIG_AGE_SECONDS:
                return None, None, "config document is stale"
        return checked, raw, None
    except ControllerConfigError as exc:
        return None, None, str(exc)[:240]
    except (OSError, UnicodeError, json.JSONDecodeError, RecursionError):
        return None, None, "config document could not be read as valid JSON"


def _atomic_write(path: str, raw: bytes) -> None:
    directory = os.path.dirname(path) or "."
    os.makedirs(directory, exist_ok=True)
    fd, temp_path = tempfile.mkstemp(prefix=".controller-config-", suffix=".tmp", dir=directory)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
        try:
            os.chmod(temp_path, 0o600)
        except OSError:
            pass
        os.replace(temp_path, path)
    finally:
        try:
            if os.path.exists(temp_path):
                os.unlink(temp_path)
        except OSError:
            pass


def apply_files(cache_path: str | None, pending_path: str | None = None) -> dict:
    """Apply a valid incoming document, otherwise a last-known-good cache, or bundled defaults."""
    global _last_revision
    with _lock:
        incoming, incoming_raw, incoming_error = _read_candidate(pending_path)
        cached, cached_raw, cached_error = _read_candidate(cache_path)
        candidates = []
        last_error = incoming_error or cached_error
        if incoming is not None:
            revision = incoming.get("revision")
            if revision is not None and _last_revision is not None and revision < _last_revision:
                incoming = None; incoming_raw = None; incoming_error = "config revision is older than the applied revision"
            else:
                candidates.append((incoming, incoming_raw, True))
        if cached is not None:
            candidates.append((cached, cached_raw, False))
        if not candidates:
            if _base_config is not None:
                _reset_bundled()
            result = {"ok": True, "source": "bundled", "active": False}
            if last_error:
                result["error"] = last_error
            return result
        for doc, raw, is_incoming in candidates:
            try:
                _apply_document(doc)
            except (ControllerConfigError, KeyError, TypeError, ValueError, AttributeError) as exc:
                last_error = str(exc)[:240]
                _reset_bundled()
                continue
            if is_incoming and cache_path and raw is not None:
                try:
                    _atomic_write(cache_path, raw)
                except OSError:
                    # The config is active for this session, but is not claimed to be cached LKG.
                    return {"ok": True, "source": "remote", "active": True, "cached": False,
                            "config_digest": hashlib.sha256(raw).hexdigest()}
                if pending_path:
                    try:
                        os.remove(pending_path)
                    except OSError:
                        pass
                if doc.get("revision") is not None: _last_revision = doc["revision"]
                return {"ok": True, "source": "remote", "active": True, "cached": True,
                        "config_digest": hashlib.sha256(raw).hexdigest()}
            if doc.get("revision") is not None: _last_revision = max(_last_revision or 0, doc["revision"])
            result = {"ok": True, "source": "cache", "active": True, "cached": True,
                      "config_digest": hashlib.sha256(raw).hexdigest()}
            if last_error:
                result["warning"] = last_error
            return result
        result = {"ok": True, "source": "bundled", "active": False}
        if last_error:
            result["error"] = last_error
        return result


def restore_bundled_for_test() -> None:
    """Reset mutable module state between offline unit tests; never touches user files."""
    with _lock:
        if _base_config is not None:
            _reset_bundled()
