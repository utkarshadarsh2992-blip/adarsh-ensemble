"""Research Engine settings. The engine is OFF unless RESEARCH_ENGINE=1; every value has a safe default."""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from enum import Enum

ENABLE_ENV = "RESEARCH_ENGINE"


def enabled() -> bool:
    """Same convention as ADARSH's own flags (== "1"), read at call time so import/init order never matters."""
    return os.getenv(ENABLE_ENV, "0").strip() == "1"


class Depth(str, Enum):
    QUICK = "quick"
    STANDARD = "standard"
    DEEP = "deep"
    ACADEMIC = "academic"

    @classmethod
    def parse(cls, value, default: "Depth | None" = None) -> "Depth":
        if isinstance(value, cls):
            return value
        try:
            return cls(str(value).strip().lower())
        except ValueError:
            return default or cls.STANDARD


@dataclass(frozen=True)
class Budget:
    max_queries: int = 6
    max_sources: int = 12      # search hits kept per round
    max_pages: int = 8         # pages / records read per round
    max_videos: int = 2
    max_rounds: int = 2
    deadline_s: float = 180.0  # soft wall-clock budget: the engine stops gathering and reports what it has
    min_good_claims: int = 3   # VERIFIED / PARTIALLY_VERIFIED claims that allow stopping before max_rounds


def budget_for(depth) -> Budget:
    depth = Depth.parse(depth)
    if depth is Depth.QUICK:
        return Budget(3, 6, 4, 0, 1, 60.0, 2)
    if depth is Depth.DEEP:
        return Budget(8, 16, 12, 3, 3, 420.0, 4)
    if depth is Depth.ACADEMIC:
        return Budget(8, 16, 10, 2, 3, 480.0, 4)
    return Budget()


def _flag(name: str, default: bool) -> bool:
    raw = os.getenv(name)
    return default if raw is None else raw.strip() == "1"


def _num(name: str, default, cast=float, lo=None, hi=None):
    try:
        value = cast(os.getenv(name, "").strip() or default)
    except (TypeError, ValueError):
        value = default
    if lo is not None:
        value = max(lo, value)
    if hi is not None:
        value = min(hi, value)
    return value


@dataclass
class ResearchConfig:
    # identity / politeness
    user_agent: str = "AdarshResearchEngine/1.0 (personal research assistant)"
    contact_email: str = ""            # sent to OpenAlex/Crossref "polite pool" only when set; never a made-up address
    respect_robots: bool = True
    # network safety (see security.py). allow_private_ips exists for tests / a trusted lab network only.
    allow_private_ips: bool = False
    allowed_ports: tuple | None = (80, 443, 8080, 8443)   # None = any port
    allow_https_downgrade: bool = False
    max_redirects: int = 5
    max_bytes: int = 2_000_000
    connect_timeout: float = 8.0
    request_timeout: float = 20.0      # wall clock for one request including redirects
    retries: int = 2
    concurrency: int = 4
    min_host_interval_s: float = 0.5
    cache_ttl_s: float = 900.0
    cache_max_entries: int = 128
    # capabilities (all optional; a missing dependency degrades gracefully and is reported)
    enable_browser: bool = False       # Playwright fallback for JavaScript pages (needs playwright + chromium)
    enable_youtube: bool = True
    enable_llm: bool = False           # off by default: heuristic planning/extraction need no model
    ollama_url: str = "http://localhost:11434"
    ollama_model: str = "llama3.2:3b"
    llm_context_chars: int = 6000
    searxng_url: str = ""              # optional self-hosted SearXNG (JSON API) as an extra free search provider
    # storage
    db_path: str = ""
    max_text_per_source: int = 20_000
    enable_vector_memory: bool = False
    # verification
    stale_after_years: float = 2.0
    numeric_tolerance: float = 0.10
    copy_similarity: float = 0.5       # document-level shingle similarity that marks one source as a copy of another
    # API
    api_key: str = ""
    max_active_jobs: int = 2
    max_jobs_kept: int = 100
    extra: dict = field(default_factory=dict)

    @classmethod
    def from_env(cls) -> "ResearchConfig":
        base = os.getenv("RESEARCH_ENGINE_DIR", "").strip() or "."
        ports = os.getenv("RESEARCH_ENGINE_PORTS", "").strip()
        allowed = cls.allowed_ports
        if ports:
            try:
                allowed = tuple(int(p) for p in ports.split(",") if p.strip())
            except ValueError:
                pass
        return cls(
            user_agent=os.getenv("RESEARCH_ENGINE_UA", "").strip() or cls.user_agent,
            contact_email=os.getenv("RESEARCH_ENGINE_CONTACT", "").strip(),
            respect_robots=_flag("RESEARCH_ENGINE_ROBOTS", True),
            allow_private_ips=_flag("RESEARCH_ENGINE_ALLOW_PRIVATE", False),
            allowed_ports=allowed,
            max_bytes=_num("RESEARCH_ENGINE_MAX_BYTES", cls.max_bytes, int, 10_000, 20_000_000),
            request_timeout=_num("RESEARCH_ENGINE_TIMEOUT_S", cls.request_timeout, float, 2.0, 120.0),
            concurrency=_num("RESEARCH_ENGINE_CONCURRENCY", cls.concurrency, int, 1, 16),
            enable_browser=_flag("RESEARCH_ENGINE_BROWSER", False),
            enable_youtube=_flag("RESEARCH_ENGINE_YOUTUBE", True),
            enable_llm=_flag("RESEARCH_ENGINE_LLM", False),
            ollama_url=os.getenv("OLLAMA_URL", "").strip() or cls.ollama_url,
            ollama_model=os.getenv("OLLAMA_MODEL", "").strip() or cls.ollama_model,
            searxng_url=os.getenv("RESEARCH_ENGINE_SEARXNG_URL", "").strip(),
            db_path=os.getenv("RESEARCH_ENGINE_DB", "").strip() or os.path.join(base, "adarsh_research.db"),
            enable_vector_memory=_flag("RESEARCH_ENGINE_VECTOR", False),
            stale_after_years=_num("RESEARCH_ENGINE_STALE_YEARS", cls.stale_after_years, float, 0.25, 50.0),
            api_key=os.getenv("RESEARCH_ENGINE_API_KEY", "").strip(),
            max_active_jobs=_num("RESEARCH_ENGINE_MAX_JOBS", cls.max_active_jobs, int, 1, 8),
        )
