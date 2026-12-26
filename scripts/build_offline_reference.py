#!/usr/bin/env python3
"""Build a bounded, curated source index for Offline Open Models.

This tool runs only during an Android build. It reads fixed source/document paths from the
checkout; it never reads app-private storage, environment variables, credentials, or chat data.
"""
from __future__ import annotations

import argparse
import json
import re
from pathlib import Path

MAX_FILE_BYTES = 128 * 1024
MAX_TOTAL_BYTES = 4 * 1024 * 1024
MAX_FILES = 180

SOURCE_ROOTS = {
    "ui/src": {".js", ".css", ".html"},
    "android/app/src/main/java/app/adarsh/ensemble": {".kt"},
    "android/app/src/main/cpp": {".cpp", ".cc", ".c", ".h", ".hpp", ".txt"},
    "actions": {".py"},
    "voice_v6": {".py"},
}
ROOT_PYTHON_ALLOWLIST = {
    "android_entry.py", "app_context.py", "app_knowledge.py", "bigtask.py", "briefing.py",
    "chat_adapter.py", "guard.py", "health.py", "learning.py", "lessons.py", "llm.py",
    "master.py", "mode_plans.py", "open_models.py", "pdf_make.py", "pdf_read.py",
    "pipeline.py", "prompts.py", "research.py", "role_prompts.py", "roles.py", "sandbox.py",
    "site_builder.py", "site_quality.py", "sources.py", "standard_agent.py", "standard_sources.py",
}
EXACT_ALLOWLIST = {
    "android/app/build.gradle.kts",
    "android/app/src/main/AndroidManifest.xml",
    "docs/OPEN_MODELS.md",
    "docs/OFFLINE_SOURCE_ACCESS.md",
}
DENIED_NAMES = {
    "securekeys.kt", "config.py", "controller_config.py", "main.py",
    "offline-app-reference.json", ".env", ".env.local", ".env.production",
}
DENIED_PARTS = {
    ".git", "build", "generated", "assets", "tests", "test", "secrets", "credentials",
    "keystore", "private", "private_data", "userdata", "user_data", "runtime", "cache",
    "history", "database", "databases", "preferences", "prefs",
}
DENIED_SUFFIXES = {
    ".env", ".json", ".db", ".sqlite", ".sqlite3", ".jks", ".keystore", ".pem", ".p12",
}
CREDENTIAL_LITERAL = re.compile(
    r"(?i)([\"']?(?:api[_ -]?key|password|passwd|secret(?:[_ -]?key)?|"
    r"access[_ -]?token|refresh[_ -]?token|auth[_ -]?token|pin)[\"']?\s*[:=]\s*)"
    r"([\"'])([^\"'\r\n]*)\2"
)
PIN_NUMBER = re.compile(r"(?i)(\bpin\s*[:=]\s*)\d{4,}\b")
TOKEN_LITERAL = re.compile(
    r"(?i)\b(?:sk-(?:proj-)?[a-z0-9_-]{8,}|gsk_[a-z0-9_-]{8,}|"
    r"nvapi-[a-z0-9_-]{8,}|AIza[a-z0-9_-]{12,}|sb_secret_[a-z0-9_-]{8,}|"
    r"eyJ[a-z0-9_-]{8,}\.[a-z0-9_-]{8,}\.[a-z0-9_-]{8,})\b"
)
BEARER_LITERAL = re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._~+/=-]+")
SETENV_CREDENTIAL_LITERAL = re.compile(
    r"(?ix)(\b(?:setenv|putenv)\s*\(\s*([\"'])[^\"']*"
    r"(?:api[_ -]?key|password|passwd|secret|token|auth)[^\"']*\2\s*,\s*)"
    r"([\"'])[^\"'\r\n]*\3"
)
ENV_ASSIGNMENT_CREDENTIAL_LITERAL = re.compile(
    r"(?ix)(\b(?:os\.)?environ\s*\[\s*([\"'])[^\"']*"
    r"(?:api[_ -]?key|password|passwd|secret|token|auth)[^\"']*\2\s*\]\s*[:=]\s*)"
    r"([\"'])[^\"'\r\n]*\3"
)
UNQUOTED_CREDENTIAL_LITERAL = re.compile(
    r"(?i)(\b(?:api[_ -]?key|password|passwd|secret(?:[_ -]?key)?|access[_ -]?token|"
    r"refresh[_ -]?token|auth[_ -]?token)\b\s*[:=]\s*)([A-Za-z0-9._~+/=-]{8,})"
)
FIXTURE_SECRET_LITERAL = re.compile(r"\b(?:TOP_[A-Z0-9_]+|SUPER_[A-Z0-9_]+|[A-Z][A-Z0-9_]*_SENTINEL)\b")

# The legacy index is intentionally small.  The reviewer index uses the complete
# tracked distributable source set (including controller/tests) and chunks it at
# read time, so no file/count truncation can masquerade as full coverage.
REVIEW_SOURCE_SUFFIXES = {
    ".py", ".kt", ".java", ".js", ".jsx", ".ts", ".tsx", ".css", ".html",
    ".cpp", ".cc", ".c", ".h", ".hpp", ".kts", ".gradle", ".sql", ".sh", ".xml",
}
REVIEW_DENIED_PARTS = (DENIED_PARTS - {"tests", "test"}) | {
    "vendor", "node_modules", ".gradle", ".cxx", "dist", "build", "generated",
    "assets", "libs", "third_party", "third-party", "coverage",
}
REVIEW_DENIED_NAMES = DENIED_NAMES - {"securekeys.kt", "config.py", "controller_config.py", "main.py"}
MAX_REVIEW_FILES = 512
# The complete tracked source now includes the bundled content agents and KQE.
# Keep its own finite budget; never truncate it to the legacy curated budget.
MAX_REVIEW_TOTAL_BYTES = 8 * 1024 * 1024
MAX_REVIEW_OUTPUT_BYTES = MAX_REVIEW_TOTAL_BYTES + 1024 * 1024
REVIEW_EXACT_ALLOWLIST = EXACT_ALLOWLIST | {"docs/QWEN_PRIMARY.md", "source_review.py"}


def _is_denied(rel: Path) -> bool:
    parts = [part.casefold() for part in rel.parts]
    name = rel.name.casefold()
    return (
        any(part in DENIED_PARTS for part in parts)
        or name in DENIED_NAMES
        or name.startswith(".env")
        or rel.suffix.casefold() in DENIED_SUFFIXES
    )


def allowed_paths(root: Path) -> list[Path]:
    """Return only fixed, in-repository source/document paths; callers cannot supply paths."""
    root = root.resolve()
    selected: set[Path] = set()
    for relative_root, suffixes in SOURCE_ROOTS.items():
        directory = root / relative_root
        if not directory.is_dir():
            continue
        for candidate in directory.rglob("*"):
            if candidate.is_symlink() or not candidate.is_file():
                continue
            rel = candidate.relative_to(root)
            if candidate.suffix.casefold() in suffixes and not _is_denied(rel):
                selected.add(rel)
    for name in ROOT_PYTHON_ALLOWLIST:
        rel = Path(name)
        if (root / rel).is_file() and not (root / rel).is_symlink() and not _is_denied(rel):
            selected.add(rel)
    for name in EXACT_ALLOWLIST:
        rel = Path(name)
        if (root / rel).is_file() and not (root / rel).is_symlink() and not _is_denied(rel):
            selected.add(rel)
    return sorted(selected, key=lambda p: p.as_posix())[:MAX_FILES]


def sanitize_source(text: str) -> str:
    """Redact credential-looking literals while preserving the surrounding source structure."""
    def redact_env_value(match):
        quote = match.group(3)
        return f"{match.group(1)}{quote}[REDACTED]{quote}"
    text = SETENV_CREDENTIAL_LITERAL.sub(redact_env_value, text)
    text = ENV_ASSIGNMENT_CREDENTIAL_LITERAL.sub(redact_env_value, text)
    text = CREDENTIAL_LITERAL.sub(lambda m: f"{m.group(1)}{m.group(2)}[REDACTED]{m.group(2)}", text)
    text = PIN_NUMBER.sub(r"\1[REDACTED]", text)
    text = TOKEN_LITERAL.sub("[REDACTED]", text)
    text = BEARER_LITERAL.sub("Bearer [REDACTED]", text)
    def redact_unquoted(match):
        value = match.group(2)
        if value.casefold() in {"os.getenv", "getenv", "environment", "none", "null", "true", "false"}:
            return match.group(0)
        return match.group(1) + "[REDACTED]"
    text = UNQUOTED_CREDENTIAL_LITERAL.sub(redact_unquoted, text)
    return FIXTURE_SECRET_LITERAL.sub("[REDACTED]", text)


def build_index(root: Path) -> dict:
    root = root.resolve()
    files = []
    total = 0
    for rel in allowed_paths(root):
        path = (root / rel).resolve()
        if root not in path.parents:
            continue
        if path.stat().st_size > MAX_FILE_BYTES:
            continue
        raw = path.read_bytes()
        if len(raw) > MAX_FILE_BYTES:
            continue
        try:
            content = sanitize_source(raw.decode("utf-8"))
        except UnicodeDecodeError:
            continue
        total += len(content.encode("utf-8"))
        if total > MAX_TOTAL_BYTES:
            raise ValueError("Curated source index exceeds the packaged size limit")
        files.append({"path": rel.as_posix(), "content": content})
    return {
        "version": 1,
        "readOnly": True,
        "policy": "Curated packaged source and architecture docs only; no runtime files, secrets, or user data.",
        "files": files,
    }


def _review_denied(relative: Path) -> bool:
    parts = {part.casefold() for part in relative.parts}
    name = relative.name.casefold()
    return (bool(parts & {part.casefold() for part in REVIEW_DENIED_PARTS})
            or name in {item.casefold() for item in REVIEW_DENIED_NAMES}
            or name.startswith(".env")
            or relative.suffix.casefold() in DENIED_SUFFIXES)


def _review_candidates(root: Path) -> list[Path]:
    """Enumerate safe source without relying on caller-supplied paths or symlinks."""
    root = root.resolve()
    candidates: set[Path] = set()
    # git ls-files makes the build deterministic and avoids untracked runtime files.
    try:
        import subprocess
        raw = subprocess.check_output(["git", "-C", str(root), "ls-files", "-z"], stderr=subprocess.DEVNULL)
        names = [item.decode("utf-8") for item in raw.split(b"\0") if item]
    except (OSError, subprocess.SubprocessError, UnicodeDecodeError):
        names = [str(path.relative_to(root)) for path in root.rglob("*") if path.is_file()]
    # Include newly introduced fixed implementation/docs even before their first
    # commit, without admitting arbitrary untracked runtime files to the snapshot.
    names = sorted(set(names) | REVIEW_EXACT_ALLOWLIST)
    for name in names:
        relative = Path(name)
        path = root / relative
        if ((relative.suffix.casefold() not in REVIEW_SOURCE_SUFFIXES and name not in REVIEW_EXACT_ALLOWLIST)
                or _review_denied(relative) or path.is_symlink() or not path.is_file()):
            continue
        try:
            resolved = path.resolve()
            if root not in resolved.parents or resolved.is_symlink():
                continue
        except OSError:
            continue
        candidates.add(relative)
    return sorted(candidates, key=lambda item: item.as_posix())


def build_review_index(root: Path) -> dict:
    """Build the complete safe tracked-source index consumed by source_review.py.

    Unlike ``build_index`` this deliberately includes implementation files such as
    config.py, controller_config.py, main.py, and SecureKeys.kt after sanitization.
    Only actual credential/runtime stores are denied.  If the safe source set grows
    beyond the package budget the build fails explicitly instead of silently dropping
    files or claiming a complete audit.
    """
    root = root.resolve()
    files = []
    total = 0
    for relative in _review_candidates(root):
        path = (root / relative).resolve()
        try:
            raw = path.read_bytes()
            content = sanitize_source(raw.decode("utf-8"))
        except (OSError, UnicodeDecodeError):
            continue
        total += len(content.encode("utf-8"))
        if total > MAX_REVIEW_TOTAL_BYTES:
            raise ValueError("Complete safe source review index exceeds the packaged size limit; no partial index was written")
        files.append({"path": relative.as_posix(), "content": content})
    if len(files) > MAX_REVIEW_FILES:
        raise ValueError("Complete safe source review index exceeds its file-count limit; no partial index was written")
    return {
        "version": 1,
        "readOnly": True,
        "reviewIndex": True,
        "policy": "Complete tracked distributable app source after secret/runtime/vendor exclusion; no runtime data.",
        "coverage": {"kind": "full-safe-tracked-source", "files": len(files), "bytes": total,
                     "chunkedBy": "source_review.MAX_CHUNK_CHARS"},
        "files": files,
    }


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument(
        "--review-output",
        type=Path,
        help="Optional separate output for the complete safe tracked-source review index.",
    )
    args = parser.parse_args()
    if args.review_output and args.review_output.resolve() == args.output.resolve():
        raise SystemExit("--review-output must be different from --output")

    def write_index(index: dict, output: Path, label: str, *,
                    max_output_bytes: int = MAX_TOTAL_BYTES + 512 * 1024) -> None:
        payload = json.dumps(index, ensure_ascii=False, separators=(",", ":"))
        if len(payload.encode("utf-8")) > max_output_bytes:
            raise SystemExit(f"Serialized {label} exceeds its output limit")
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(payload, encoding="utf-8")
        print(f"Built {label}: {len(index['files'])} files, {len(payload.encode('utf-8'))} bytes")

    # Keep the legacy Offline Open Models asset curated and bounded. The complete
    # review snapshot is intentionally a separate asset consumed only by source_review.py.
    write_index(build_index(args.root), args.output, "curated read-only source index")
    if args.review_output:
        write_index(build_review_index(args.root), args.review_output, "full read-only source review index",
                    max_output_bytes=MAX_REVIEW_OUTPUT_BYTES)


if __name__ == "__main__":
    main()
