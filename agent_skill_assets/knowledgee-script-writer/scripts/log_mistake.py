#!/usr/bin/env python3
"""Thin adapter routing script-writer mistakes to the central knowledgee-kqe paired logger (W07)."""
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
    parser = argparse.ArgumentParser(description="Log a script-stage mistake into the canonical KQE paired registry.")
    parser.add_argument("--video-dir", required=True, type=Path)
    parser.add_argument("--mistake", "--description", dest="description", required=True)
    parser.add_argument("--prevention", "--title", dest="title", required=True)
    parser.add_argument("--category", default="production")
    parser.add_argument("--format", dest="fmt", default="all", choices=("all", "reels", "shorts", "long_form"))
    parser.add_argument("--evidence", default=None)
    parser.add_argument("--root-cause", dest="root_cause", default=None)
    valid_agents = (
        "manager", "script_writer", "fact_checker",
        "visual_thumbnail", "video_editor", "all",
        "agent1", "agent2", "agent3", "agent4",
    )
    parser.add_argument("--target-agent", default="script_writer", choices=valid_agents)
    parser.add_argument("--confirm", "--confirmed", dest="confirm", action="store_true",
                        help="Required explicit confirmation flag for a real confirmed mistake")
    parser.add_argument("--enforce", choices=("code", "reviewer"), default="reviewer")
    parser.add_argument("--check-json", default=None)
    args = parser.parse_args(argv)

    try:
        if not args.confirm:
            raise ValueError("pass --confirm only for a real confirmed mistake")
        _load_kqe()
        from mistakes import mistake_logger

        spec = json.loads(args.check_json) if args.check_json else {
            "kind": "reviewer_checklist",
            "message": args.title.strip(),
        }
        cli = [
            "--add",
            "--video-dir", str(args.video_dir.resolve()),
            "--stage", "script",
            "--category", args.category.strip(),
            "--format", args.fmt,
            "--description", args.description.strip(),
            "--title", args.title.strip(),
            "--prevent", args.title.strip(),
            "--enforce", args.enforce,
            "--target-agent", args.target_agent,
            "--check-json", json.dumps(spec, ensure_ascii=False),
        ]
        if args.evidence and args.evidence.strip():
            cli.extend(["--evidence", args.evidence.strip()])
        if args.root_cause and args.root_cause.strip():
            cli.extend(["--root-cause", args.root_cause.strip()])
        return mistake_logger.main(cli)
    except Exception as exc:
        print(f"KQE BLOCKED: {exc}", file=sys.stderr)
        return 3


if __name__ == "__main__":
    raise SystemExit(main())
