"""Plain dataclasses (no third-party dependency) for everything the engine produces. All have to_dict()."""
from __future__ import annotations

from dataclasses import dataclass, field, fields, is_dataclass
from datetime import datetime, timezone
from enum import Enum
from typing import Any


def utcnow_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def to_jsonable(obj: Any) -> Any:
    if is_dataclass(obj) and not isinstance(obj, type):
        return {f.name: to_jsonable(getattr(obj, f.name)) for f in fields(obj)}
    if isinstance(obj, Enum):
        return obj.value
    if isinstance(obj, (list, tuple, set, frozenset)):
        return [to_jsonable(x) for x in obj]
    if isinstance(obj, dict):
        return {str(k): to_jsonable(v) for k, v in obj.items()}
    if isinstance(obj, datetime):
        return obj.isoformat()
    return obj


class _Dict:
    def to_dict(self) -> dict:
        return to_jsonable(self)


class SourceType(str, Enum):
    WEB = "web"
    WIKIPEDIA = "wikipedia"
    ARXIV = "arxiv"
    OPENALEX = "openalex"
    CROSSREF = "crossref"
    SEMANTIC_SCHOLAR = "semantic_scholar"
    YOUTUBE = "youtube"
    UNKNOWN = "unknown"


class EvidenceState(str, Enum):
    VERIFIED = "VERIFIED"
    PARTIALLY_VERIFIED = "PARTIALLY_VERIFIED"
    DISPUTED = "DISPUTED"
    INCONCLUSIVE = "INCONCLUSIVE"
    UNVERIFIED = "UNVERIFIED"


class EvidenceRelation(str, Enum):
    SUPPORTS = "supports"
    CONTRADICTS = "contradicts"
    MENTIONS = "mentions"


@dataclass
class SearchHit(_Dict):
    title: str
    url: str
    snippet: str | None = None
    provider: str = "web"
    published_date: str | None = None
    abstract: str | None = None       # scholarly APIs return one: it is real fetched text and can be quoted
    authors: list = field(default_factory=list)
    metadata: dict = field(default_factory=dict)


@dataclass
class SourceRecord(_Dict):
    url: str
    canonical_url: str
    title: str | None = None
    authors: list = field(default_factory=list)
    publisher: str | None = None
    published_date: str | None = None
    accessed_at: str = field(default_factory=utcnow_iso)
    source_type: SourceType = SourceType.WEB
    content_hash: str | None = None
    text: str = ""
    accessible: bool = True
    error: str | None = None
    metadata: dict = field(default_factory=dict)


@dataclass
class ClaimCandidate(_Dict):
    """A sentence taken from a source, with the exact quote that supports it."""
    text: str
    quote: str
    source: SourceRecord
    locator: str = ""                 # e.g. "t=123s" for transcripts


@dataclass
class EvidenceItem(_Dict):
    source_url: str
    quote: str = ""
    relation: EvidenceRelation = EvidenceRelation.SUPPORTS
    quality: float = 0.5
    published_date: str | None = None
    quote_valid: bool = True          # the quote was found verbatim (modulo whitespace/quote glyphs) in the stored source text
    lineage_id: str = ""              # sources with the same id trace back to one origin and count once
    locator: str = ""


@dataclass
class ClaimRecord(_Dict):
    text: str
    normalized: str
    evidence: list = field(default_factory=list)
    state: EvidenceState = EvidenceState.UNVERIFIED
    confidence: float = 0.0
    notes: str | None = None
    limitations: list = field(default_factory=list)
    independent_sources: int = 0


@dataclass
class VideoRecord(_Dict):
    video_id: str
    url: str
    title: str | None = None
    channel: str | None = None
    published_date: str | None = None
    duration_seconds: int | None = None
    transcript_available: bool = False
    transcript_source: str | None = None
    transcript_language: str | None = None
    transcript_error: str | None = None
    segments: list = field(default_factory=list)
    text: str = ""
    analysis_level: str = "metadata_only"   # "transcript" | "metadata_only"; never implies audio/visual understanding
    summary: str | None = None


@dataclass
class Gap(_Dict):
    kind: str          # no_sources | no_primary_source | insufficient_evidence | conflict | stale | uncovered_subquestion | provider_failure
    detail: str
    claim: str = ""

    def __str__(self) -> str:
        return f"{self.kind}: {self.detail}"


@dataclass
class ResearchPlan(_Dict):
    intent: str
    sub_questions: list = field(default_factory=list)
    search_queries: list = field(default_factory=list)
    youtube_queries: list = field(default_factory=list)
    source_preferences: list = field(default_factory=list)
    depth: str = "standard"
    time_sensitive: bool = False
    notes: str | None = None


@dataclass
class ProgressEvent(_Dict):
    stage: str
    message: str
    data: dict = field(default_factory=dict)
    ts: str = field(default_factory=utcnow_iso)


@dataclass
class ResearchReport(_Dict):
    question: str
    depth: str
    plan: ResearchPlan
    sources: list = field(default_factory=list)
    videos: list = field(default_factory=list)
    claims: list = field(default_factory=list)
    gaps: list = field(default_factory=list)
    assessments: dict = field(default_factory=dict)      # source url -> {score, tier, primary, reasons}
    method_notes: str = ""
    provider_failures: list = field(default_factory=list)
    related_sessions: list = field(default_factory=list)
    markdown: str = ""
    generated_at: str = field(default_factory=utcnow_iso)
    session_id: str | None = None
