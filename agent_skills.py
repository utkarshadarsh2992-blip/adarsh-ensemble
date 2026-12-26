"""Safe, documentation-only Knowledgee skill access for two model aliases.

This module deliberately does not import, execute, or expose the uploaded package
scripts.  It only reads a small allow-list of Markdown and template resources
from the repository-owned ``agent_skill_assets`` directory.
"""

from __future__ import annotations

import os
import re
import stat
from pathlib import Path, PurePosixPath
from typing import Any


ROOT = Path(__file__).resolve().parent
ASSETS_ROOT = ROOT / "agent_skill_assets"

SKILL_NAMES = (
    "knowledgee-channel-manager",
    "knowledgee-kqe",
    "knowledgee-script-writer",
)
SUPPORTED_MODELS = frozenset({"kimi-k3.1-pro", "gemini-3.8-flash"})

# These are context and resource bounds, not model output-token limits.  The
# caller remains free to request any output length supported by its provider.
MAX_RESOURCE_CHARS = 24_000
MAX_CONTEXT_CHARS = 32_000
MAX_CORE_CHARS = 17_000
MAX_SHARED_KQE_CHARS = 5_000

_RUNTIME_NOTICE = (
    "Runtime boundary: reading this skill is documentation-only. Use the separate "
    "content draft, quality-check, independent-review and social-account tools for "
    "actual operations; their returned status is authoritative. No generic shell, "
    "arbitrary filesystem or generated-code execution is available. Never claim "
    "KQE PASS, review, connected account, upload or approval without current tool "
    "evidence. Social publishing needs a verified account, current complete QA and "
    "a fresh native user confirmation of the exact packet; a model cannot approve."
)

# OpenAI function-tool format.  Keep this object JSON-serializable and stable;
# the parent transport can pass it directly as a tool definition.
READ_SKILL_TOOL = {
    "type": "function",
    "function": {
        "name": "read_agent_skill",
        "description": (
            "Read an allow-listed Knowledgee skill document or output template. "
            "Documentation only: scripts are never executed and arbitrary paths "
            "are rejected."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "skill": {
                    "type": "string",
                    "enum": list(SKILL_NAMES),
                    "description": "Exact Knowledgee skill package name.",
                },
                "path": {
                    "type": "string",
                    "default": "SKILL.md",
                    "description": (
                        "SKILL.md, references/*.md, templates/*.json|*.csv|*.md, "
                        "or scripts/factcheck/reviewer_prompt_template.md."
                    ),
                },
            },
            "required": ["skill"],
            "additionalProperties": False,
        },
    },
}

# Task classification is intentionally lexical and conservative.  It selects
# documentation, not a model and not an executable workflow.
_WRITER_TERMS = (
    "script",
    "scriptwriter",
    "writer",
    "screenplay",
    "hook",
    "hinglish",
    "voiceover",
    "scene",
    "retention",
    "creative direction",
    "director_blueprint",
    "claims_blind",
)
_MANAGER_TERMS = (
    "channel manager",
    "channel",
    "instagram",
    "youtube",
    "insta",
    "yt",
    "content calendar",
    "content plan",
    "analytics",
    "seo",
    "hashtag",
    "platform",
    "brief",
    "inventory",
    "media plan",
    "packaging",
    "strategy",
    "distribution",
    "metadata",
)
_KQE_TERMS = (
    "kqe",
    "quality engine",
    "fact-check",
    "fact check",
    "factcheck",
    "blind review",
    "independent review",
    "reviewer",
    "approval packet",
    "validation",
    "verify",
    "verification",
    "pass report",
    "escalated_flag",
    "kqe_",
)

_BLOCKED_PATH_MARKERS = frozenset(
    {
        ".env",
        "secret",
        "secrets",
        "credential",
        "credentials",
        "password",
        "token",
        "private",
    }
)


def _error(message: str, *, skill: Any = None, path: Any = None) -> dict[str, Any]:
    """Return a non-sensitive, structured tool error."""

    result: dict[str, Any] = {"ok": False, "error": message, "content": "", "text": ""}
    if isinstance(skill, str):
        result["skill"] = skill
    if isinstance(path, str):
        result["path"] = path
    return result


def _safe_component_path(value: Any) -> tuple[PurePosixPath | None, str | None]:
    """Validate a user-provided documentation path without touching the FS."""

    if not isinstance(value, str) or not value:
        return None, "path must be a non-empty relative string"
    if "\x00" in value or "\\" in value:
        return None, "path must use safe relative POSIX separators"
    if re.match(r"^[A-Za-z]:", value):
        return None, "drive-qualified paths are not allowed"
    pp = PurePosixPath(value)
    if pp.is_absolute() or ".." in pp.parts or "." in pp.parts:
        return None, "absolute, parent, and dot paths are not allowed"
    if any(part.casefold() in _BLOCKED_PATH_MARKERS for part in pp.parts):
        return None, "secret and credential-like paths are blocked"
    if not pp.parts:
        return None, "empty path is not allowed"
    return pp, None


def _is_allowed_path(path: PurePosixPath) -> bool:
    parts = path.parts
    if path.as_posix() == "SKILL.md":
        return True
    if len(parts) >= 2 and parts[0] == "references":
        return path.suffix.lower() == ".md"
    if len(parts) >= 2 and parts[0] == "templates":
        return path.suffix.lower() in {".json", ".csv", ".md"}
    return path.as_posix() == "scripts/factcheck/reviewer_prompt_template.md"


def _lstat_no_symlink(path: Path) -> os.stat_result | None:
    """Return lstat only for a present, non-symlink path."""

    try:
        info = path.lstat()
    except FileNotFoundError:
        return None
    if stat.S_ISLNK(info.st_mode):
        return None
    return info


def _safe_skill_dir(skill: str) -> Path | None:
    """Resolve a known skill directory while rejecting symlinked ancestors."""

    if skill not in SKILL_NAMES:
        return None
    root_info = _lstat_no_symlink(ASSETS_ROOT)
    if root_info is None or not stat.S_ISDIR(root_info.st_mode):
        return None
    current = ASSETS_ROOT
    for component in skill.split("/"):
        current = current / component
        info = _lstat_no_symlink(current)
        if info is None or not stat.S_ISDIR(info.st_mode):
            return None
    return current


def _resource_path(skill: str, path: PurePosixPath) -> Path | None:
    skill_dir = _safe_skill_dir(skill)
    if skill_dir is None:
        return None
    current = skill_dir
    for component in path.parts:
        current = current / component
        info = _lstat_no_symlink(current)
        if info is None:
            return None
        if component != path.parts[-1] and not stat.S_ISDIR(info.st_mode):
            return None
    info = _lstat_no_symlink(current)
    if info is None or not stat.S_ISREG(info.st_mode):
        return None
    # Belt-and-suspenders containment check; symlink checks above are the
    # primary guard and this never reads a resolved path outside skill_dir.
    try:
        current.resolve(strict=True).relative_to(skill_dir.resolve(strict=True))
    except (FileNotFoundError, OSError, ValueError):
        return None
    return current


def _documented_resources(skill: str) -> list[str]:
    """List only allow-listed regular files, without following symlinks."""

    skill_dir = _safe_skill_dir(skill)
    if skill_dir is None:
        return []
    found: list[str] = []

    def walk(directory: Path, prefix: tuple[str, ...] = ()) -> None:
        try:
            entries = sorted(os.scandir(directory), key=lambda entry: entry.name)
        except OSError:
            return
        for entry in entries:
            if entry.is_symlink():
                continue
            rel = PurePosixPath(*(prefix + (entry.name,)))
            try:
                is_dir = entry.is_dir(follow_symlinks=False)
                is_file = entry.is_file(follow_symlinks=False)
            except OSError:
                continue
            if is_dir:
                walk(Path(entry.path), prefix + (entry.name,))
            elif is_file and _is_allowed_path(rel):
                found.append(rel.as_posix())

    walk(skill_dir)
    return found


def _bounded(text: str, limit: int) -> tuple[str, bool]:
    if len(text) <= limit:
        return text, False
    marker = "\n\n[Documentation truncated by the safe runtime loader.]"
    keep = max(0, limit - len(marker))
    return text[:keep] + marker, True


def read_skill(skill: str, path: str = "SKILL.md") -> dict[str, Any]:
    """Read one safe, allow-listed documentation/template resource.

    The return value is always a JSON-friendly dictionary.  Invalid or unsafe
    requests return ``ok=False`` rather than exposing a filesystem exception or
    attempting a fallback read.
    """

    if not isinstance(skill, str) or skill not in SKILL_NAMES:
        return _error("unknown skill; choose one of the three supported skill names", skill=skill)
    pp, problem = _safe_component_path(path)
    if problem:
        return _error(problem, skill=skill, path=path)
    assert pp is not None
    if not _is_allowed_path(pp):
        return _error(
            "resource is not documentation/template allow-listed; scripts and arbitrary files are blocked",
            skill=skill,
            path=path,
        )
    candidate = _resource_path(skill, pp)
    if candidate is None:
        return _error(
            "resource is missing or blocked because a path component is not a regular non-symlink file",
            skill=skill,
            path=path,
        )
    try:
        raw = candidate.read_bytes()
    except (OSError, ValueError):
        return _error("resource could not be read safely", skill=skill, path=path)
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        return _error("only UTF-8 documentation/templates are readable", skill=skill, path=path)
    text, truncated = _bounded(text, MAX_RESOURCE_CHARS)
    resources = _documented_resources(skill)
    note = (
        "Read-only documentation/template text. No bundled script was executed. "
        + _RUNTIME_NOTICE
    )
    if truncated:
        note += " The returned text was truncated to the safe resource bound."
    return {
        "ok": True,
        "skill": skill,
        "path": pp.as_posix(),
        "content": text,
        "text": text,
        "truncated": truncated,
        "available": resources,
        "note": note,
    }


def _task_roles(question: str) -> tuple[str, ...]:
    lowered = question.casefold()
    roles: list[str] = []
    def mentioned(terms: tuple[str, ...]) -> bool:
        return any(re.search(r"(?<!\w)" + re.escape(term) + (r"(?!\w)" if not term.endswith("_") else ""),
                             lowered) for term in terms)

    if mentioned(_WRITER_TERMS):
        roles.append("knowledgee-script-writer")
    if mentioned(_MANAGER_TERMS):
        roles.append("knowledgee-channel-manager")
    if mentioned(_KQE_TERMS):
        roles.append("knowledgee-kqe")
    return tuple(roles)


def _core_excerpt(skill: str) -> str:
    result = read_skill(skill)
    if not result.get("ok"):
        return ""
    content = str(result["content"])
    text, _ = _bounded(content, MAX_CORE_CHARS)
    return text


def context_for(alias: str, question: str) -> str:
    """Build bounded skill context for supported aliases and relevant tasks.

    Ordinary chat receives an empty string.  A supported alias receives all
    three-role availability plus the compact shared KQE boundary, and the core
    document for each role selected by the question.  Role defaults are hints,
    not restrictions: either supported alias can use any of the three roles.
    """

    if alias not in SUPPORTED_MODELS or not isinstance(question, str):
        return ""
    roles = _task_roles(question)
    if not roles:
        return ""

    default = "writer" if alias == "kimi-k3.1-pro" else "channel manager"
    chunks = [
        "Knowledgee skill context (task-relevant; bounded and read-only).",
        f"Supported alias: {alias}. All three roles are available to this alias: "
        "script writer, channel manager, and shared KQE. Choose by the task, not by a hard model restriction.",
        f"Default routing hint only: {alias} is the default {default} where applicable; this does not limit other roles.",
        _RUNTIME_NOTICE,
        "Shared KQE availability: use its documented checks, claim/review boundaries, and approval workflow as guidance. "
        "A document excerpt is not a KQE run or PASS and does not establish independent review or human approval.",
    ]
    # Keep KQE guardrails available whenever a Knowledgee task is selected,
    # without flooding ordinary chat or duplicating full docs unnecessarily.
    kqe_excerpt = _core_excerpt("knowledgee-kqe")
    if kqe_excerpt:
        kqe_excerpt, _ = _bounded(kqe_excerpt, MAX_SHARED_KQE_CHARS)
        chunks.append("\n--- Shared KQE core excerpt ---\n" + kqe_excerpt)
    for role in roles:
        excerpt = _core_excerpt(role)
        if excerpt:
            chunks.append(f"\n--- {role} core excerpt ---\n{excerpt}")
    context, _ = _bounded("\n\n".join(chunks), MAX_CONTEXT_CHARS)
    return context


__all__ = [
    "ASSETS_ROOT",
    "READ_SKILL_TOOL",
    "SKILL_NAMES",
    "SUPPORTED_MODELS",
    "context_for",
    "read_skill",
]
