"""Constrained runtime adapter for the bundled Knowledgee Quality Engine.

This module is the only model-facing KQE surface.  It deliberately exposes
content drafts and read-only quality reports, never reports/state/approval
writes, arbitrary paths, publishing, or generated code execution.
"""
from __future__ import annotations

import asyncio
import contextlib
import copy
import errno
import fcntl
import hashlib
import importlib
import io
import inspect
import json
import math
import os
from pathlib import Path
import re
import shutil
import tempfile
import threading
from typing import Any, Mapping


# The parent Android integration is expected to pass one of these exact aliases.
KIMI_ALIAS = "kimi-k3.1-pro"
GEMINI_ALIAS = "gemini-3.8-flash"
SUPPORTED_MODEL_ALIASES = frozenset({KIMI_ALIAS, GEMINI_ALIAS})

# Kept intentionally narrow.  These are model-authored handoff inputs, not a
# general file API.  The engine may create reports and state below these dirs.
DRAFT_PATHS = {
    "01_brief/brief.json": "brief",
    "01_brief/seo_package.json": "seo_package",
    "02_script/script.json": "script",
    "02_script/research_notes.json": "research_notes",
}
REPORT_STAGES = ("manager", "factcheck", "script", "visual", "video")
SLUG_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
MAX_DRAFT_BYTES = 512 * 1024
MAX_STRING_BYTES = 128 * 1024
MAX_NESTING = 24
MAX_LIST_ITEMS = 4096
MAX_OBJECT_KEYS = 512
MAX_RETURN_BYTES = 512 * 1024

# Central reports are intentionally not model-writable, including these paths.
_DISALLOWED_REPORT_NAMES = {
    "claims_blind.json",
    "factcheck_report.json",
    "coverage_review.json",
    "visual_audit.json",
    "edit_review.json",
    "kqe_state.json",
    "mistake_log.json",
    "custom_checks.json",
    "approval_packet.md",
}

_ENGINE_LOCK = threading.Lock()
_ENGINE_CACHE: tuple[Any, Any, Any] | None = None
_ENGINE_ERROR: str | None = None


class RuntimeInputError(ValueError):
    """An untrusted tool argument was rejected before touching the workspace."""


class RuntimeBlocked(RuntimeError):
    """The configured runtime or authoritative engine is not operational."""


def _error(code: str, message: str, *, model_alias: str | None = None, **extra: Any) -> dict[str, Any]:
    result: dict[str, Any] = {
        "ok": False,
        "status": "BLOCKED",
        "error_code": code,
        "message": message[:2000],
    }
    if model_alias is not None:
        result["model_alias"] = model_alias
    result.update(extra)
    return result


def _validate_model(model_alias: Any) -> str:
    if not isinstance(model_alias, str) or model_alias not in SUPPORTED_MODEL_ALIASES:
        raise RuntimeInputError(
            "model_alias must be one of: " + ", ".join(sorted(SUPPORTED_MODEL_ALIASES))
        )
    return model_alias


def _workspace_root(*, create: bool = True) -> Path:
    raw = os.environ.get("ADARSH_AGENT_WORKSPACE", "")
    if not raw or not os.path.isabs(raw):
        raise RuntimeBlocked(
            "ADARSH_AGENT_WORKSPACE must be configured as an absolute app-private directory"
        )
    root = Path(raw)
    if root.is_symlink():
        raise RuntimeBlocked("ADARSH_AGENT_WORKSPACE must not be a symlink")
    if create:
        try:
            root.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            raise RuntimeBlocked(f"cannot create configured workspace: {exc}") from exc
    if not root.exists() or not root.is_dir() or root.is_symlink():
        raise RuntimeBlocked("configured workspace is not a real directory")
    return root.resolve()


def _slug(value: Any, label: str) -> str:
    if not isinstance(value, str) or not SLUG_RE.fullmatch(value) or value in {".", ".."}:
        raise RuntimeInputError(f"{label} must be a safe project/channel slug")
    return value


def _argument_value(args: Mapping[str, Any], primary: str, alternate: str, label: str) -> Any:
    value = args.get(primary)
    other = args.get(alternate)
    if value is not None and other is not None and value != other:
        raise RuntimeInputError(f"conflicting {primary}/{alternate}")
    if value is None:
        value = other
    return _slug(value, label)


def _safe_existing_directory(path: Path, *, create: bool = True) -> Path:
    if path.is_symlink():
        raise RuntimeBlocked(f"unsafe symlink in workspace: {path.name}")
    if create:
        path.mkdir(parents=True, exist_ok=True)
    if not path.exists() or not path.is_dir() or path.is_symlink():
        raise RuntimeBlocked(f"workspace component is not a real directory: {path}")
    return path


def _project_path(args: Mapping[str, Any], *, create: bool = True) -> tuple[Path, str, str]:
    root = _workspace_root(create=create)
    channel = _argument_value(args, "channel_slug", "channel_id", "channel slug")
    project = _argument_value(args, "project_slug", "project_id", "project slug")
    channel_dir = _safe_existing_directory(root / channel, create=create)
    # Shared rules are channel-wide and remain owned by KQE.  Creating this
    # directory does not let the model write into it.
    if create:
        _safe_existing_directory(channel_dir / "shared", create=True)
    project_dir = _safe_existing_directory(channel_dir / project, create=create)
    resolved_root = root.resolve()
    resolved_project = project_dir.resolve()
    if not resolved_project.is_relative_to(resolved_root) or resolved_project == resolved_root:
        raise RuntimeBlocked("project path escaped configured workspace")
    return resolved_project, channel, project


def _runtime_lock(root: Path):
    """Acquire a no-follow, process-wide lock for adapter mutations/runs."""
    lock = root / ".kqe_runtime.lock"
    if lock.is_symlink():
        raise RuntimeBlocked("runtime lock is a symlink")
    flags = os.O_CREAT | os.O_RDWR
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW
    try:
        fd = os.open(lock, flags, 0o600)
    except OSError as exc:
        if exc.errno == errno.ELOOP:
            raise RuntimeBlocked("runtime lock symlink refused") from exc
        raise RuntimeBlocked(f"cannot open runtime lock: {exc}") from exc
    stream = os.fdopen(fd, "a+")
    try:
        fcntl.flock(stream.fileno(), fcntl.LOCK_EX)
        yield stream
    finally:
        try:
            fcntl.flock(stream.fileno(), fcntl.LOCK_UN)
        finally:
            stream.close()


# Make _runtime_lock usable as a context manager without importing any more
# package code into the model-facing surface.
_runtime_lock = contextlib.contextmanager(_runtime_lock)


def _ensure_no_symlink_ancestors(base: Path, target: Path) -> None:
    current = target.parent
    base = base.resolve()
    while True:
        if current.is_symlink():
            raise RuntimeBlocked(f"symlink path component refused: {current}")
        if current == base:
            return
        if not current.is_relative_to(base):
            raise RuntimeBlocked("path escaped configured workspace")
        if current == current.parent:
            raise RuntimeBlocked("workspace path traversal")
        current = current.parent


def _json_size(value: Any, *, depth: int = 0) -> int:
    if depth > MAX_NESTING:
        raise RuntimeInputError("draft JSON nesting is too deep")
    if isinstance(value, str):
        size = len(value.encode("utf-8"))
        if size > MAX_STRING_BYTES:
            raise RuntimeInputError("draft string is too large")
        return size
    if value is None or isinstance(value, (bool, int)):
        return 1
    if isinstance(value, float):
        if not math.isfinite(value):
            raise RuntimeInputError("draft contains a non-finite number")
        return 1
    if isinstance(value, list):
        if len(value) > MAX_LIST_ITEMS:
            raise RuntimeInputError("draft list is too large")
        return sum(_json_size(item, depth=depth + 1) for item in value)
    if isinstance(value, dict):
        if len(value) > MAX_OBJECT_KEYS:
            raise RuntimeInputError("draft object has too many keys")
        return sum(_json_size(k, depth=depth + 1) + _json_size(v, depth=depth + 1) for k, v in value.items())
    raise RuntimeInputError(f"unsupported JSON value: {type(value).__name__}")


def _validated_draft(value: Any) -> tuple[dict[str, Any], bytes]:
    if not isinstance(value, dict):
        raise RuntimeInputError("draft content must be a JSON object")
    _json_size(value)
    try:
        encoded = json.dumps(value, ensure_ascii=False, allow_nan=False, indent=2).encode("utf-8") + b"\n"
    except (TypeError, ValueError, OverflowError) as exc:
        raise RuntimeInputError(f"draft is not finite JSON: {exc}") from exc
    if len(encoded) > MAX_DRAFT_BYTES:
        raise RuntimeInputError(f"draft exceeds {MAX_DRAFT_BYTES} bytes")
    return value, encoded


def _atomic_write_json(path: Path, payload: bytes, base: Path) -> None:
    _ensure_no_symlink_ancestors(base, path)
    if path.is_symlink():
        raise RuntimeBlocked(f"refusing to replace symlink: {path.name}")
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.parent.is_symlink():
        raise RuntimeBlocked(f"refusing symlink directory: {path.parent}")
    fd, temporary = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    temp = Path(temporary)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp, path)
        try:
            dir_fd = os.open(path.parent, os.O_RDONLY)
            try:
                os.fsync(dir_fd)
            finally:
                os.close(dir_fd)
        except OSError:
            pass
    finally:
        temp.unlink(missing_ok=True)


def _load_json_file(path: Path) -> Any:
    if path.is_symlink():
        raise RuntimeBlocked(f"report symlink refused: {path.name}")
    with path.open(encoding="utf-8-sig") as handle:
        return json.load(handle)


def _load_engine() -> tuple[Any, Any, Any]:
    """Load only the checked-in engine modules; never run a model/subprocess here."""
    global _ENGINE_CACHE, _ENGINE_ERROR
    with _ENGINE_LOCK:
        if _ENGINE_CACHE is not None:
            return _ENGINE_CACHE
        if _ENGINE_ERROR is not None:
            raise RuntimeBlocked(_ENGINE_ERROR)
        scripts = Path(__file__).resolve().parent / "agent_skill_assets" / "knowledgee-kqe" / "scripts"
        if not scripts.is_dir():
            _ENGINE_ERROR = f"bundled KQE scripts directory missing: {scripts}"
            raise RuntimeBlocked(_ENGINE_ERROR)
        # The bundled engine uses deliberate absolute imports (kqe_paths,
        # retry_controller, checks, factcheck, ...).  Keeping this one trusted
        # directory first avoids accidentally importing a repository module.
        import sys
        if str(scripts) not in sys.path:
            sys.path.insert(0, str(scripts))
        try:
            engine = importlib.import_module("kqe_engine")
            paths = importlib.import_module("kqe_paths")
            retry = importlib.import_module("retry_controller")
        except Exception as exc:
            _ENGINE_ERROR = (
                f"bundled KQE unavailable: {type(exc).__name__}: {exc}. "
                "Install the KQE runtime dependency (Pillow is required at import time)."
            )
            raise RuntimeBlocked(_ENGINE_ERROR) from exc
        _ENGINE_CACHE = (engine, paths, retry)
        return _ENGINE_CACHE


def _capabilities() -> dict[str, Any]:
    pillow: dict[str, Any]
    try:
        import PIL
        pillow = {"available": True, "version": str(getattr(PIL, "__version__", "unknown"))}
    except Exception as exc:
        pillow = {"available": False, "error": f"{type(exc).__name__}: {exc}"}
    binaries = {
        name: {"available": shutil.which(name) is not None, "path": shutil.which(name)}
        for name in ("ffmpeg", "ffprobe", "fc-match")
    }
    try:
        _load_engine()
        engine = {"available": True}
    except Exception as exc:
        engine = {"available": False, "error": str(exc)[:1000]}
    return {
        "engine": engine,
        "pillow": pillow,
        "binaries": binaries,
        "media_checks": {
            "visual": bool(engine["available"] and pillow["available"]),
            "video": bool(engine["available"] and all(v["available"] for v in binaries.values() if v is not None)),
        },
    }


def _report_path(project: Path, stage: str) -> Path:
    if stage not in REPORT_STAGES:
        raise RuntimeInputError(f"unsupported quality stage: {stage}")
    folder = {"manager": "01_brief", "factcheck": "02_script", "script": "02_script", "visual": "03_visuals", "video": "04_edit"}[stage]
    return project / folder / f"kqe_{stage}_report.json"


def _host_project(project: Any, *, create: bool = False) -> Path:
    """Resolve a host-only project reference without accepting arbitrary paths.

    Host callers may pass the same ``{channel_slug, project_slug}`` mapping as
    the tools, or an already resolved project directory returned by their own
    coordinator.  A path must be exactly two levels below the configured
    workspace (channel/project), not an arbitrary descendant.
    """
    if isinstance(project, Mapping):
        resolved, _, _ = _project_path(project, create=create)
        return resolved
    if not isinstance(project, (str, os.PathLike)):
        raise RuntimeInputError("host project must be a slug mapping or an absolute project path")
    root = _workspace_root(create=create)
    candidate = Path(project)
    if not candidate.is_absolute():
        raise RuntimeInputError("host project path must be absolute")
    if candidate.is_symlink():
        raise RuntimeBlocked("host project path must not be a symlink")
    resolved = candidate.resolve()
    if not resolved.is_relative_to(root) or len(resolved.relative_to(root).parts) != 2:
        raise RuntimeInputError("host project path must be exactly workspace/channel/project")
    channel, slug = resolved.relative_to(root).parts
    _slug(channel, "channel slug")
    _slug(slug, "project slug")
    _safe_existing_directory(root / channel, create=create)
    if create:
        _safe_existing_directory(root / channel / "shared", create=True)
    _safe_existing_directory(resolved, create=create)
    return resolved


def _review_payload_bytes(payload: Mapping[str, Any]) -> bytes:
    """Use the same deterministic bytes as central ``kqe_paths.save``."""
    _, encoded = _validated_draft(dict(payload))
    return encoded


def get_blind_review_input(project: Any) -> dict[str, Any]:
    """Prepare the exact sanitized claim payload for a fresh host reviewer.

    This is intentionally not in :data:`KQE_TOOLS`.  The returned reviewer
    input contains only ``payload`` and the bundled prompt; it contains no
    writer notes, source URLs, draft context, conversation history, or project
    path.  The trusted extractor writes/refreshes only ``claims_blind.json``
    under the project lock so the later save can cryptographically bind the
    independent response to this snapshot.
    """
    project_dir = _host_project(project, create=True)
    root = _workspace_root(create=True)
    capabilities = _capabilities()
    if not capabilities["engine"]["available"]:
        raise RuntimeBlocked(capabilities["engine"].get("error", "bundled KQE unavailable"))
    _, paths, retry = _load_engine()
    extractor = importlib.import_module("factcheck.extract_blind_claims")
    blind_path = project_dir / "02_script" / "claims_blind.json"
    script_path = project_dir / "02_script" / "script.json"
    if script_path.is_symlink() or blind_path.is_symlink():
        raise RuntimeBlocked("blind review input symlink refused")
    with _runtime_lock(root):
        payload = extractor.extract(project_dir)
        payload_bytes = _review_payload_bytes(payload)
        _atomic_write_json(blind_path, payload_bytes, project_dir)
        input_digest = retry.fingerprint(project_dir, "factcheck")
    prompt_path = Path(__file__).resolve().parent / "agent_skill_assets" / "knowledgee-kqe" / "scripts" / "factcheck" / "reviewer_prompt_template.md"
    prompt = prompt_path.read_text(encoding="utf-8")[:12000]
    return {
        "payload": copy.deepcopy(payload),
        "prompt": prompt,
        "blind_payload_digest": hashlib.sha256(payload_bytes).hexdigest(),
        "input_digest": input_digest,
    }


def save_independent_review(
    project: Any,
    payload_snapshot: Mapping[str, Any],
    review: Mapping[str, Any],
    *,
    offline: bool = False,
) -> dict[str, Any]:
    """Persist one host-produced independent review and run central factcheck.

    The model-facing executor cannot call this function.  It is for the
    parent coordinator after a fresh opposite-alias reviewer returns JSON.
    The current script/research extraction and payload bytes are rechecked
    under lock before ``factcheck_report.json`` is atomically written.  A
    missing ``blind_payload_digest`` is filled from the current exact file;
    an explicitly supplied mismatching digest is rejected.
    """
    if not isinstance(payload_snapshot, Mapping) or not isinstance(review, Mapping):
        raise RuntimeInputError("payload_snapshot and review must be JSON objects")
    project_dir = _host_project(project, create=True)
    root = _workspace_root(create=True)
    capabilities = _capabilities()
    if not capabilities["engine"]["available"]:
        raise RuntimeBlocked(capabilities["engine"].get("error", "bundled KQE unavailable"))
    engine, _, retry = _load_engine()
    extractor = importlib.import_module("factcheck.extract_blind_claims")
    snapshot_payload = payload_snapshot.get("payload", payload_snapshot)
    if not isinstance(snapshot_payload, Mapping):
        raise RuntimeInputError("payload_snapshot.payload must be an object")
    _validated_draft(dict(snapshot_payload))
    root_blind = project_dir / "02_script" / "claims_blind.json"
    root_review = project_dir / "02_script" / "factcheck_report.json"
    with _runtime_lock(root):
        current_payload = extractor.extract(project_dir)
        if dict(current_payload) != dict(snapshot_payload):
            raise RuntimeBlocked("script/research inputs changed after blind payload was issued")
        payload_bytes = _review_payload_bytes(current_payload)
        _atomic_write_json(root_blind, payload_bytes, project_dir)
        snapshot_input_digest = payload_snapshot.get("input_digest")
        if snapshot_input_digest is not None:
            current_input_digest = retry.fingerprint(project_dir, "factcheck")
            if snapshot_input_digest != current_input_digest:
                raise RuntimeBlocked("script/research/review inputs changed after blind payload was issued")
        blind_digest = hashlib.sha256(payload_bytes).hexdigest()
        review_doc = copy.deepcopy(dict(review))
        if set(review_doc) - {"claims", "blind_payload_digest"}:
            raise RuntimeInputError("independent review contains unsupported fields")
        if not isinstance(review_doc.get("claims"), list):
            raise RuntimeInputError("independent review must contain a claims list")
        supplied_digest = review_doc.get("blind_payload_digest")
        if supplied_digest is None:
            review_doc["blind_payload_digest"] = blind_digest
        elif supplied_digest not in {blind_digest, hashlib.sha256(json.dumps(current_payload, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode("utf-8")).hexdigest()}:
            raise RuntimeBlocked("independent review blind_payload_digest does not match current claims")
        review_bytes = _review_payload_bytes(review_doc)
        _atomic_write_json(root_review, review_bytes, project_dir)
        captured_out, captured_err = io.StringIO(), io.StringIO()
        try:
            with contextlib.redirect_stdout(captured_out), contextlib.redirect_stderr(captured_err):
                exit_code = int(engine.run(project_dir, "factcheck", retry=False, skip_http=offline))
        except Exception as exc:
            raise RuntimeBlocked(f"factcheck engine failed: {type(exc).__name__}: {exc}") from exc
        report_path = _report_path(project_dir, "factcheck")
        if not report_path.is_file() or report_path.is_symlink():
            raise RuntimeBlocked("factcheck engine returned without a report")
        report = _load_json_file(report_path)
    if not isinstance(report, dict) or report.get("stage") != "factcheck":
        raise RuntimeBlocked("factcheck report envelope is invalid")
    return _final_result(
        "save_independent_review", "host-independent-review", report, exit_code,
        capabilities=capabilities,
        output=(captured_out.getvalue() + captured_err.getvalue())[:16000],
        offline=offline,
    )


async def independent_review(
    project: Any,
    author_alias: str,
    reviewer_callback: Any,
    *,
    offline: bool = False,
) -> dict[str, Any]:
    """Coordinate a fresh host reviewer without exposing author context.

    ``reviewer_callback`` is called with exactly two positional values:
    ``(sanitized_claim_payload, trusted_reviewer_prompt)``.  It may be sync or
    async and must return the central five-field-per-claim review JSON.  The
    callback is never given a project path, author draft, sources, or history.
    """
    author = _validate_model(author_alias)
    if not callable(reviewer_callback):
        raise RuntimeInputError("reviewer_callback must be callable")
    packet = await asyncio.to_thread(get_blind_review_input, project)
    payload = copy.deepcopy(packet["payload"])
    prompt = str(packet["prompt"])
    returned = reviewer_callback(payload, prompt)
    review = await returned if inspect.isawaitable(returned) else returned
    result = await asyncio.to_thread(
        save_independent_review, project, packet, review, offline=offline
    )
    result["author_alias"] = author
    result["independent_reviewer"] = True
    return result


def get_current_approval(project: Any) -> dict[str, Any]:
    """Build/read the current local approval packet; never approves it."""
    project_dir = _host_project(project, create=True)
    root = _workspace_root(create=True)
    capabilities = _capabilities()
    if not capabilities["engine"]["available"]:
        raise RuntimeBlocked(capabilities["engine"].get("error", "bundled KQE unavailable"))
    approval = importlib.import_module("approval.approval_gate")
    with _runtime_lock(root):
        captured_out, captured_err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(captured_out), contextlib.redirect_stderr(captured_err):
            exit_code = int(approval.gate(project_dir))
        packet_path = project_dir / "05_approval" / "approval_packet.md"
        if not packet_path.is_file() or packet_path.is_symlink():
            raise RuntimeBlocked("approval gate returned without a packet")
        packet = packet_path.read_bytes()
    status = "AWAITING_USER_APPROVAL" if exit_code == 4 else "BLOCKED" if exit_code else "APPROVED"
    return {
        "ok": status == "AWAITING_USER_APPROVAL",
        "status": status,
        "exit_code": exit_code,
        "packet": packet.decode("utf-8", "replace")[:MAX_RETURN_BYTES],
        "packet_sha256": hashlib.sha256(packet).hexdigest(),
        "capabilities": _bounded(capabilities),
        "gate_output": (captured_out.getvalue() + captured_err.getvalue())[:8000],
    }


def approve_current_packet(project: Any, expected_digest: str, actual_user_reply: str) -> dict[str, Any]:
    """Relay an exact human response only if the shown packet is unchanged.

    This host-only helper is deliberately absent from :data:`KQE_TOOLS` and
    accepts no model-supplied approval field.  It performs local approval only;
    the central gate has no publishing or upload path.
    """
    if not isinstance(expected_digest, str) or not re.fullmatch(r"[0-9a-f]{64}", expected_digest):
        raise RuntimeInputError("expected_digest must be a SHA-256 hex digest")
    if not isinstance(actual_user_reply, str) or not actual_user_reply.strip() or len(actual_user_reply) > 2000:
        raise RuntimeInputError("actual_user_reply must be bounded nonempty text")
    project_dir = _host_project(project, create=False)
    root = _workspace_root(create=False)
    approval = importlib.import_module("approval.approval_gate")
    packet_path = project_dir / "05_approval" / "approval_packet.md"
    with _runtime_lock(root):
        if not packet_path.is_file() or packet_path.is_symlink():
            raise RuntimeBlocked("current awaiting approval packet is missing")
        current = packet_path.read_bytes()
        if hashlib.sha256(current).hexdigest() != expected_digest:
            return {"ok": False, "status": "STALE", "message": "approval packet changed; show the new exact packet before asking again"}
        captured_out, captured_err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(captured_out), contextlib.redirect_stderr(captured_err):
            exit_code = int(approval.gate(project_dir, actual_user_reply))
        updated = packet_path.read_bytes()
    status = "APPROVED" if exit_code == 0 else "AWAITING_USER_APPROVAL" if exit_code == 4 else "BLOCKED"
    return {
        "ok": status == "APPROVED",
        "status": status,
        "exit_code": exit_code,
        "packet_sha256": hashlib.sha256(updated).hexdigest(),
        "gate_output": (captured_out.getvalue() + captured_err.getvalue())[:8000],
        "message": "local approval recorded; no publishing or upload was performed",
    }


def _bounded(value: Any, *, depth: int = 0) -> Any:
    """Bound report data without changing measurements or check semantics."""
    if depth > 7:
        return "[truncated]"
    if isinstance(value, str):
        return value if len(value) <= 4000 else value[:3997] + "..."
    if value is None or isinstance(value, (bool, int, float)):
        return value
    if isinstance(value, list):
        items = [_bounded(item, depth=depth + 1) for item in value[:128]]
        if len(value) > 128:
            items.append("[truncated]")
        return items
    if isinstance(value, dict):
        result = {}
        for key in list(value)[:128]:
            result[str(key)] = _bounded(value[key], depth=depth + 1)
        if len(value) > 128:
            result["_truncated"] = True
        return result
    return str(value)[:4000]


def _report_view(report: Mapping[str, Any]) -> dict[str, Any]:
    # Include the complete canonical envelope fields and bounded checks/metrics;
    # do not expose arbitrary project files.
    keys = (
        "schema_version", "stage", "attempt", "max_attempts", "status",
        "checks", "failed_checks", "escalation_note", "timestamp", "input_digest", "metrics",
    )
    return {key: _bounded(report[key]) for key in keys if key in report}


def _warnings(report: Mapping[str, Any]) -> list[dict[str, Any]]:
    return [
        _bounded(check)
        for check in report.get("checks", [])
        if isinstance(check, dict) and check.get("passed") is True
        and "WARNING" in str(check.get("message", ""))
    ]


def _missing_prerequisites(report: Mapping[str, Any], capabilities: Mapping[str, Any]) -> list[str]:
    missing: list[str] = []
    if not capabilities.get("engine", {}).get("available"):
        missing.append("bundled KQE engine import (Pillow is required at import time)")
    for name, item in capabilities.get("binaries", {}).items():
        if not item.get("available"):
            missing.append(f"{name} binary for media checks")
    for check in report.get("failed_checks", []):
        if not isinstance(check, dict):
            continue
        text = f"{check.get('id', '')} {check.get('measured', '')} {check.get('message', '')}".lower()
        if any(token in text for token in ("missing", "not found", "filenotfound", "prerequisite", "blocked", "pillow", "ffmpeg", "ffprobe")):
            missing.append(str(check.get("message") or check.get("id") or "missing prerequisite")[:1000])
    # preserve order while deduplicating
    return list(dict.fromkeys(missing))[:64]


def _reviewer_prompt(status: str, output: str) -> str | None:
    if status != "PENDING_REVIEW" and "Give a NEW isolated reviewer" not in output:
        return None
    prompt_path = Path(__file__).resolve().parent / "agent_skill_assets" / "knowledgee-kqe" / "scripts" / "factcheck" / "reviewer_prompt_template.md"
    try:
        text = prompt_path.read_text(encoding="utf-8")
    except OSError:
        return "Independent review is required; bundled reviewer prompt is unavailable."
    return text[:12000]


def _final_result(tool: str, model_alias: str, report: Mapping[str, Any], exit_code: int,
                  *, capabilities: Mapping[str, Any], output: str = "", offline: bool = False) -> dict[str, Any]:
    status = str(report.get("status", "BLOCKED"))
    result: dict[str, Any] = {
        "ok": status == "PASS",
        "tool": tool,
        "model_alias": model_alias,
        "status": status,
        "exit_code": exit_code,
        "report": _report_view(report),
        "failed_checks": _bounded(report.get("failed_checks", [])),
        "warnings": _warnings(report),
        "missing_prerequisites": _missing_prerequisites(report, capabilities),
        "capabilities": _bounded(dict(capabilities)),
    }
    prompt = _reviewer_prompt(status, output)
    if prompt is not None:
        result["reviewer_prompt"] = prompt
        result["reviewer_prompt_required"] = True
    if offline:
        result["offline_mode"] = True
        result["warnings"].append({
            "id": "KQE_OFFLINE_MODE",
            "type": "operational",
            "passed": True,
            "measured": "HTTP checks skipped",
            "threshold": "explicit offline mode only",
            "message": "URL syntax was checked without live public reachability; this is not evidence that sources are reachable or valid.",
            "rule_origin": "runtime",
        })
    return result


def _save_content_draft(args: Mapping[str, Any], model_alias: str) -> dict[str, Any]:
    project, _, _ = _project_path(args, create=True)
    path_value = args.get("path")
    if not isinstance(path_value, str) or path_value not in DRAFT_PATHS:
        raise RuntimeInputError("path must be one of the four fixed draft JSON paths")
    if path_value.split("/")[-1] in _DISALLOWED_REPORT_NAMES or path_value.startswith("/") or ".." in Path(path_value).parts:
        raise RuntimeInputError("draft path is not allowed")
    if "content" not in args:
        raise RuntimeInputError("content is required")
    content, payload = _validated_draft(args["content"])
    root = _workspace_root(create=True)
    target = project / path_value
    with _runtime_lock(root):
        _atomic_write_json(target, payload, project)
    return {
        "ok": True,
        "tool": "save_content_draft",
        "model_alias": model_alias,
        "status": "SAVED",
        "channel_slug": args.get("channel_slug", args.get("channel_id")),
        "project_slug": args.get("project_slug", args.get("project_id")),
        "path": path_value,
        "bytes": len(payload),
        "content_sha256": hashlib.sha256(payload).hexdigest(),
        "draft_kind": DRAFT_PATHS[path_value],
    }


def _run_quality_check(args: Mapping[str, Any], model_alias: str) -> dict[str, Any]:
    project, _, _ = _project_path(args, create=True)
    stage = args.get("stage")
    if stage not in REPORT_STAGES:
        raise RuntimeInputError("stage must be manager, factcheck, script, visual, or video")
    retry = args.get("retry", False)
    offline = args.get("offline", False)
    if type(retry) is not bool or type(offline) is not bool:
        raise RuntimeInputError("retry and offline must be booleans")
    root = _workspace_root(create=True)
    capabilities = _capabilities()
    if not capabilities["engine"]["available"]:
        return _error(
            "KQE_DEPENDENCY_BLOCKED",
            capabilities["engine"].get("error", "bundled KQE engine unavailable"),
            model_alias=model_alias,
            tool="run_quality_check",
            stage=stage,
            capabilities=capabilities,
            missing_prerequisites=["Pillow and bundled KQE engine import"],
        )
    engine, _, _ = _load_engine()
    # Stage setup is constrained to the central fixed folder map; no input file
    # is fabricated here.  The engine decides malformed/missing/PENDING status.
    with _runtime_lock(root):
        captured_out, captured_err = io.StringIO(), io.StringIO()
        try:
            with contextlib.redirect_stdout(captured_out), contextlib.redirect_stderr(captured_err):
                exit_code = int(engine.run(project, stage, retry=retry, skip_http=offline))
        except Exception as exc:
            return _error(
                "KQE_ENGINE_BLOCKED",
                f"{type(exc).__name__}: {exc}",
                model_alias=model_alias,
                tool="run_quality_check",
                stage=stage,
                capabilities=capabilities,
            )
    report_path = _report_path(project, stage)
    if not report_path.is_file() or report_path.is_symlink():
        return _error(
            "KQE_REPORT_MISSING",
            "authoritative engine returned without a readable stage report",
            model_alias=model_alias,
            tool="run_quality_check",
            stage=stage,
            exit_code=exit_code,
            capabilities=capabilities,
        )
    try:
        report = _load_json_file(report_path)
    except Exception as exc:
        return _error(
            "KQE_REPORT_UNREADABLE",
            f"{type(exc).__name__}: {exc}",
            model_alias=model_alias,
            tool="run_quality_check",
            stage=stage,
            exit_code=exit_code,
            capabilities=capabilities,
        )
    if not isinstance(report, dict) or report.get("stage") != stage:
        return _error(
            "KQE_REPORT_INVALID",
            "authoritative report envelope is invalid",
            model_alias=model_alias,
            tool="run_quality_check",
            stage=stage,
            exit_code=exit_code,
            capabilities=capabilities,
        )
    return _final_result(
        "run_quality_check", model_alias, report, exit_code,
        capabilities=capabilities,
        output=(captured_out.getvalue() + captured_err.getvalue())[:16000],
        offline=offline,
    )


def _read_quality_report(args: Mapping[str, Any], model_alias: str) -> dict[str, Any]:
    project, _, _ = _project_path(args, create=False)
    stage = args.get("stage")
    if stage not in REPORT_STAGES:
        raise RuntimeInputError("stage must be manager, factcheck, script, visual, or video")
    root = _workspace_root(create=False)
    capabilities = _capabilities()
    path = _report_path(project, stage)
    if not path.exists():
        return {
            "ok": False, "tool": "read_quality_report", "model_alias": model_alias,
            "status": "MISSING", "stage": stage, "report": None,
            "capabilities": _bounded(capabilities),
        }
    with _runtime_lock(root):
        try:
            report = _load_json_file(path)
            engine, _, retry = _load_engine()
            # ledger() also verifies the report digest against the persistent
            # state and replays any interrupted central commit journal.
            state = retry.ledger(project)
            expected = retry.fingerprint(project, stage)
        except Exception as exc:
            return _error(
                "KQE_REPORT_BLOCKED",
                f"{type(exc).__name__}: {exc}",
                model_alias=model_alias,
                tool="read_quality_report",
                stage=stage,
                capabilities=capabilities,
            )
    if not isinstance(report, dict) or report.get("stage") != stage:
        return _error("KQE_REPORT_INVALID", "stored report envelope is invalid", model_alias=model_alias,
                      tool="read_quality_report", stage=stage, capabilities=capabilities)
    actual = report.get("input_digest")
    if actual != expected:
        return {
            "ok": False, "tool": "read_quality_report", "model_alias": model_alias,
            "status": "STALE", "stage": stage, "report": _report_view(report),
            "expected_input_digest": expected, "stored_input_digest": actual,
            "message": "stored report does not match current fixed inputs; run the stage again",
            "capabilities": _bounded(capabilities),
        }
    state_record = state.get(stage) if isinstance(state, dict) else None
    return {
        "ok": report.get("status") == "PASS",
        "tool": "read_quality_report", "model_alias": model_alias,
        "status": report.get("status"), "stage": stage,
        "report": _report_view(report),
        "failed_checks": _bounded(report.get("failed_checks", [])),
        "warnings": _warnings(report),
        "missing_prerequisites": _missing_prerequisites(report, capabilities),
        "capabilities": _bounded(capabilities),
        "state_attempt": state_record.get("attempt") if isinstance(state_record, dict) else None,
    }


def _quality_status(args: Mapping[str, Any], model_alias: str) -> dict[str, Any]:
    project, channel, project_slug = _project_path(args, create=False)
    capabilities = _capabilities()
    reports: dict[str, Any] = {}
    for stage in REPORT_STAGES:
        path = _report_path(project, stage)
        if not path.is_file() or path.is_symlink():
            reports[stage] = {"status": "MISSING", "attempt": None}
            continue
        try:
            report = _load_json_file(path)
            reports[stage] = {
                "status": report.get("status") if isinstance(report, dict) else "INVALID",
                "attempt": report.get("attempt") if isinstance(report, dict) else None,
                "failed_check_ids": [
                    c.get("id") for c in (report.get("failed_checks", []) if isinstance(report, dict) else [])
                    if isinstance(c, dict) and isinstance(c.get("id"), str)
                ][:64],
            }
        except Exception as exc:
            reports[stage] = {"status": "BLOCKED", "error": f"{type(exc).__name__}: {exc}"}
    return {
        "ok": True,
        "tool": "quality_status",
        "model_alias": model_alias,
        "status": "READY" if capabilities["engine"]["available"] else "BLOCKED",
        "channel_slug": channel,
        "project_slug": project_slug,
        "reports": reports,
        "capabilities": _bounded(capabilities),
    }


def _execute_tool_sync(name: str, args: Any, model_alias: Any) -> dict[str, Any]:
    try:
        alias = _validate_model(model_alias)
        if not isinstance(args, Mapping):
            raise RuntimeInputError("tool arguments must be a JSON object")
        if name == "save_content_draft":
            return _save_content_draft(args, alias)
        if name == "run_quality_check":
            return _run_quality_check(args, alias)
        if name == "read_quality_report":
            return _read_quality_report(args, alias)
        if name == "quality_status":
            return _quality_status(args, alias)
        if name == "run_independent_review":
            return _error(
                "HOST_ONLY_DELEGATE",
                "independent review requires the host coordinator callback; model tools cannot call or write reviewer output",
                model_alias=alias,
                tool="run_independent_review",
            )
        return _error("UNKNOWN_TOOL", f"unsupported KQE tool: {name}", model_alias=alias)
    except RuntimeInputError as exc:
        return _error("INVALID_ARGUMENT", str(exc), model_alias=model_alias if isinstance(model_alias, str) else None)
    except RuntimeBlocked as exc:
        return _error("KQE_RUNTIME_BLOCKED", str(exc), model_alias=model_alias if isinstance(model_alias, str) else None)
    except Exception as exc:
        # Never turn an adapter exception into a PASS or synthetic report.
        return _error("KQE_RUNTIME_ERROR", f"{type(exc).__name__}: {exc}", model_alias=model_alias if isinstance(model_alias, str) else None)


async def execute_tool(name: str, args: Mapping[str, Any], model_alias: str) -> dict[str, Any]:
    """Execute one allowlisted KQE operation without blocking the event loop."""
    return await asyncio.to_thread(_execute_tool_sync, name, args, model_alias)


def _schema(name: str, description: str, properties: dict[str, Any], required: list[str]) -> dict[str, Any]:
    return {
        "type": "function",
        "function": {
            "name": name,
            "description": description,
            "parameters": {
                "type": "object",
                "additionalProperties": False,
                "properties": properties,
                "required": required,
            },
        },
    }


_COMMON_IDS = {
    "channel_slug": {"type": "string", "pattern": SLUG_RE.pattern, "maxLength": 64},
    "project_slug": {"type": "string", "pattern": SLUG_RE.pattern, "maxLength": 64},
}
KQE_TOOLS = [
    _schema(
        "save_content_draft",
        "Atomically save one bounded JSON content handoff. Only the four fixed draft paths are accepted; reports, state, approvals, media reviews, and arbitrary files cannot be written.",
        {**_COMMON_IDS, "path": {"type": "string", "enum": sorted(DRAFT_PATHS)}, "content": {"type": "object"}},
        ["channel_slug", "project_slug", "path", "content"],
    ),
    _schema(
        "run_quality_check",
        "Run the bundled authoritative KQE engine for the selected project/stage. Returns the real canonical report, measurements, failures, retry/escalation state, and review prerequisites. Offline mode only skips live URL reachability and is explicitly labeled.",
        {**_COMMON_IDS, "stage": {"type": "string", "enum": list(REPORT_STAGES)}, "retry": {"type": "boolean", "default": False}, "offline": {"type": "boolean", "default": False}},
        ["channel_slug", "project_slug", "stage"],
    ),
    _schema(
        "read_quality_report",
        "Read a fixed stored KQE report only after checking its persistent ledger and current-input digest. Stale or tampered reports are never presented as current.",
        {**_COMMON_IDS, "stage": {"type": "string", "enum": list(REPORT_STAGES)}},
        ["channel_slug", "project_slug", "stage"],
    ),
    _schema(
        "quality_status",
        "Return capability status and the five fixed-stage report summaries for only the selected project.",
        dict(_COMMON_IDS),
        ["channel_slug", "project_slug"],
    ),
    _schema(
        "run_independent_review",
        "Request a host-coordinated fresh independent fact review. The model cannot supply a callback, see author context, write factcheck_report.json, or approve the result; the host must delegate this request to an opposite-alias reviewer.",
        dict(_COMMON_IDS),
        ["channel_slug", "project_slug"],
    ),
]

__all__ = [
    "KQE_TOOLS", "KIMI_ALIAS", "GEMINI_ALIAS", "SUPPORTED_MODEL_ALIASES",
    "DRAFT_PATHS", "execute_tool", "get_blind_review_input",
    "save_independent_review", "independent_review", "get_current_approval",
    "approve_current_packet",
]
