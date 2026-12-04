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
    r"(?i)\b(?:sk-(?:proj-)?[a-z0-9_-]{16,}|gsk_[a-z0-9_-]{16,}|"
    r"AIza[a-z0-9_-]{20,}|sb_secret_[a-z0-9_-]{12,}|"
    r"eyJ[a-z0-9_-]{16,}\.[a-z0-9_-]{16,}\.[a-z0-9_-]{16,})\b"
)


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
    text = CREDENTIAL_LITERAL.sub(lambda m: f"{m.group(1)}{m.group(2)}[REDACTED]{m.group(2)}", text)
    text = PIN_NUMBER.sub(r"\1[REDACTED]", text)
    return TOKEN_LITERAL.sub("[REDACTED]", text)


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


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    index = build_index(args.root)
    payload = json.dumps(index, ensure_ascii=False, separators=(",", ":"))
    if len(payload.encode("utf-8")) > MAX_TOTAL_BYTES + 512 * 1024:
        raise SystemExit("Serialized source index exceeds its output limit")
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(payload, encoding="utf-8")
    print(f"Built read-only source index: {len(index['files'])} files, {len(payload.encode('utf-8'))} bytes")


if __name__ == "__main__":
    main()
