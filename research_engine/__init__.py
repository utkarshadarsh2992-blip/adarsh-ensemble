"""ADARSH Research Engine: an optional, self-contained research add-on.

ADARSH never imports this package unless RESEARCH_ENGINE=1 and a hook asks for it. Importing the package itself is
free of side effects (no network, no files, no third-party imports); heavy parts load lazily on first use.
"""
from __future__ import annotations

__version__ = "1.0.0"

_LAZY = {
    "ResearchConfig": "config", "Depth": "config", "budget_for": "config", "enabled": "config",
    "ResearchEngine": "engine", "ResearchReport": "schemas", "EvidenceState": "schemas",
}
__all__ = sorted(_LAZY) + ["__version__"]


def __getattr__(name: str):
    module = _LAZY.get(name)
    if module is None:
        raise AttributeError(f"module 'research_engine' has no attribute {name!r}")
    import importlib
    return getattr(importlib.import_module(f".{module}", __name__), name)
