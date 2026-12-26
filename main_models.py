"""Main-chat provider/model catalog and strict registry resolution.

This is intentionally separate from Open Models: manual server IDs, local GGUF IDs,
and the Open Models server endpoint never enter this catalog.
"""
from __future__ import annotations

from dataclasses import replace

import config


class ModelSelectionError(ValueError):
    """A selected main-chat model is unknown, disabled, or not configured."""


def _excluded(alias: str, provider: str) -> bool:
    low = alias.lower()
    return (provider == "open_models_server"
            or low.startswith(("server:", "manual-server:", "offline:")))


def catalog() -> dict:
    """Return registry metadata only; never expose API keys or probe provider endpoints."""
    disabled = getattr(config, "DISABLED_LABELS", frozenset()) or frozenset()
    rows = []
    for alias, spec in config.REGISTRY.items():
        if _excluded(str(alias), str(spec.provider)):
            continue
        provider = config.PROVIDERS.get(spec.provider)
        is_disabled = config.base_label(str(alias)) in disabled or str(alias) in disabled
        ready = bool(provider and provider.slots()) and not is_disabled
        metadata = dict(getattr(spec, "extra", {}) or {})
        rows.append({
            "id": str(alias),
            "name": str(metadata.get("catalog_name") or alias),
            "provider": str(spec.provider),
            "model": str(spec.model),
            "ready": ready,
            "primary": bool(metadata.get("primary", False)),
            "reason": "disabled" if is_disabled else ("key_missing" if not ready else ""),
        })
    rows.sort(key=lambda row: (not row["primary"], row["id"] != "gpt-oss-120b", row["provider"], row["name"].lower()))
    return {"ok": True, "models": rows}


def resolve(alias: object, *, allow_content_unkeyed: bool = False) -> config.ModelSpec:
    """Resolve one enabled, keyed registry alias without substitutes or cross-provider fallback."""
    if not isinstance(alias, str) or not alias or len(alias) > 120 or "#" in alias:
        raise ModelSelectionError("Selected model alias is invalid. Choose a model from the provider list.")
    spec = config.REGISTRY.get(alias)
    if spec is None or _excluded(alias, str(getattr(spec, "provider", ""))):
        raise ModelSelectionError("Selected model is not in the main-chat registry. Open Models server models remain separate.")
    disabled = getattr(config, "DISABLED_LABELS", frozenset()) or frozenset()
    if config.base_label(alias) in disabled or alias in disabled:
        raise ModelSelectionError(f"{alias} is disabled in Controller. Enable it there or choose another model.")
    if spec.provider in (getattr(config, "DISABLED_PROVIDERS", frozenset()) or frozenset()):
        raise ModelSelectionError(f"{alias} provider is disabled in Controller.")
    provider = config.PROVIDERS.get(spec.provider)
    if provider is None or not provider.slots():
        # Only this explicit content route can dispatch absent slots to the strict exhaustion evaluator.
        if not (allow_content_unkeyed and alias in {"kimi-k3.1-pro", "gemini-3.8-flash"} and provider is not None):
            raise ModelSelectionError(f"{alias} is not ready: add or enable its provider key in Controller.")
    return replace(spec, label=alias, role="standard", fallbacks=())
