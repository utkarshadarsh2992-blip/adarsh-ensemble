#!/usr/bin/env python3
"""Thin adapter delegating blind claim extraction to central knowledgee-kqe (W01, W02, W10)."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import sys


def _load_kqe():
    env = os.environ.get("KQE_ROOT")
    candidates = []
    if env:
        p = Path(env).resolve()
        candidates.extend([p / "scripts", p])
    candidates.append(Path(__file__).resolve().parents[2] / "knowledgee-kqe" / "scripts")
    for c in candidates:
        if (c / "kqe_paths.py").is_file():
            if str(c) not in sys.path:
                sys.path.insert(0, str(c))
            return c
    raise RuntimeError("knowledgee-kqe/scripts not found; set KQE_ROOT or place knowledgee-kqe alongside this package")


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Extract sanitized blind claims via central knowledgee-kqe.")
    parser.add_argument("--video-dir", type=Path, help="Video project root containing 02_script/script.json")
    parser.add_argument("--script", type=Path, help="Direct path to script.json")
    parser.add_argument("--output", type=Path, help="Output path for claims_blind.json")
    parser.add_argument("--require-claims", action="store_true", help="Fail if extracted claims list is empty")
    args = parser.parse_args(argv)

    try:
        _load_kqe()
        from kqe_paths import load, save
        from factcheck import extract_blind_claims as core_extract

        if args.video_dir:
            root = args.video_dir.resolve()
            payload = core_extract.extract(root)
            out_path = args.output.resolve() if args.output else (root / "02_script" / "claims_blind.json")
        elif args.script:
            script_path = args.script.resolve()
            script_data = load(script_path)
            research_path = script_path.parent / "research_notes.json"
            research_data = load(research_path) if research_path.exists() else None
            payload = core_extract.extract_from_script_data(script_data, research_data)
            out_path = args.output.resolve() if args.output else (script_path.parent / "claims_blind.json")
        else:
            raise ValueError("Provide --video-dir or --script")

        if args.require_claims and not payload.get("claims"):
            raise ValueError("--require-claims set, but extracted claims list is empty")

        try:
            unchanged = out_path.exists() and load(out_path) == payload
        except (ValueError, OSError):
            unchanged = False
        if not unchanged:
            save(out_path, payload)
        print(json.dumps(payload, ensure_ascii=False))
        return 0
    except ValueError as exc:
        print(f"Blind extraction failed: {exc}", file=sys.stderr)
        return 1
    except Exception as exc:
        print(f"KQE BLOCKED: {exc}", file=sys.stderr)
        return 3


if __name__ == "__main__":
    raise SystemExit(main())
