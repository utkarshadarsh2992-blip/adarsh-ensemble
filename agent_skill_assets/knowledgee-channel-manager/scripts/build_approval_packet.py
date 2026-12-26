#!/usr/bin/env python3
"""Thin CLI adapter delegating approval packet assembly to central knowledgee-kqe/scripts/approval/approval_gate.py."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

from manager_core import resolve_kqe_scripts


def build(video: Path):
    """Delegate packet assembly to central approval_gate.build."""
    resolve_kqe_scripts()
    from approval import approval_gate
    return approval_gate.build(Path(video).resolve())


def _extract_approval_text(approval_path: Path) -> str:
    raw = approval_path.read_text(encoding="utf-8").strip()
    if not raw:
        return ""
    try:
        parsed = json.loads(raw)
    except ValueError:
        return raw
    if isinstance(parsed, str):
        return parsed.strip()
    if isinstance(parsed, dict):
        for key in ("user_approved", "confirmation", "approval", "text", "phrase", "message"):
            val = parsed.get(key)
            if isinstance(val, str) and val.strip():
                return val.strip()
    raise ValueError(f"approval file {approval_path} does not contain a confirmation string")


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        description="Assemble a private Markdown approval packet via central knowledgee-kqe."
    )
    parser.add_argument("video_dir", nargs="?", type=Path, help="Video project directory")
    parser.add_argument("--video-dir", dest="video_dir_flag", type=Path, default=None,
                        help="Video project directory (optional flag alias)")
    parser.add_argument("--user-approved", metavar="USER_CONFIRMATION_TEXT", default=None,
                        help="Explicit human approval confirmation string")
    parser.add_argument("--approval", type=Path, default=None,
                        help="Optional approval JSON or text file containing the confirmation string")
    args = parser.parse_args(argv)
    target = args.video_dir_flag or args.video_dir
    if target is None:
        parser.error("video_dir is required")
    try:
        approval_text = args.user_approved
        if approval_text is None and args.approval is not None:
            approval_text = _extract_approval_text(args.approval)
        resolve_kqe_scripts()
        from approval import approval_gate
        return approval_gate.gate(target.resolve(), approval=approval_text)
    except Exception as exc:
        print(f"KQE BLOCKED: {exc}", file=sys.stderr)
        return 3


if __name__ == "__main__":
    raise SystemExit(main())
