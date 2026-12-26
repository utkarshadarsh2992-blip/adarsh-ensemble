#!/usr/bin/env python3
"""Thin script-writer adapter delegating validation to central knowledgee-kqe (W02-W06, W10-W11, W15, KQE-14)."""
from __future__ import annotations

import argparse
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
    parser = argparse.ArgumentParser(description="Run script QA via central knowledgee-kqe.")
    parser.add_argument("--video-dir", type=Path, help="Video project root (preferred)")
    parser.add_argument("--script", type=Path, help="Path to 02_script/script.json (infers --video-dir)")
    parser.add_argument("--retry", action="store_true", help="Run as explicit KQE retry")
    parser.add_argument("--skip-http", action="store_true", help="Skip live URL reachability checks")
    args = parser.parse_args(argv)

    try:
        _load_kqe()
        import kqe_engine

        if args.video_dir:
            root = args.video_dir.resolve()
        elif args.script:
            sp = args.script.resolve()
            root = sp.parent.parent if sp.parent.name == "02_script" else sp.parent
        else:
            raise ValueError("Provide --video-dir or --script")

        return kqe_engine.run(root, "script", retry=args.retry, skip_http=args.skip_http)
    except Exception as exc:
        print(f"KQE BLOCKED: {exc}", file=sys.stderr)
        return 3


if __name__ == "__main__":
    raise SystemExit(main())
