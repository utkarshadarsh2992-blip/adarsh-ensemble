#!/usr/bin/env python3
"""Thin adapter routing manager mistake logging to the central knowledgee-kqe paired logger (CM-03, CM-04)."""

import argparse
import json
import sys
from pathlib import Path

from manager_core import AGENT_TO_STAGE, AGENTS, FORMATS, require, resolve_kqe_scripts, text


def main(argv=None):
    p = argparse.ArgumentParser(description="Log a confirmed mistake into the canonical KQE paired registry.")
    p.add_argument("--video-dir", required=True, type=Path)
    p.add_argument("--category", choices=("production", "analytics"), default="production")
    p.add_argument("--format", choices=(*FORMATS, "all"), default="all")
    p.add_argument("--target-agent", required=True, choices=AGENTS)
    p.add_argument("--evidence", required=True)
    p.add_argument("--issue", required=True)
    p.add_argument("--prevent", required=True)
    p.add_argument("--enforcement", choices=("reviewer", "code"), default="reviewer")
    p.add_argument("--title-max", type=int)
    p.add_argument("--report-check")
    p.add_argument("--confirm", "--confirmed", dest="confirm", action="store_true")
    a = p.parse_args(argv)

    try:
        require(a.confirm, "pass --confirm only for a real confirmed mistake")
        for k in ("evidence", "issue", "prevent"):
            require(text(getattr(a, k)), f"missing {k}")
        resolve_kqe_scripts()
        from mistakes import mistake_logger

        stage = AGENT_TO_STAGE[a.target_agent]
        spec = None
        enforce = a.enforcement
        if enforce == "code" and a.title_max is not None and stage == "manager":
            spec = {
                "kind": "metric_threshold",
                "field": "metrics.title_chars",
                "operator": "<=",
                "value": a.title_max,
                "message": a.prevent.strip(),
            }
        else:
            enforce = "reviewer"
            spec = {
                "kind": "reviewer_checklist",
                "message": a.prevent.strip(),
                "evidence": a.evidence.strip(),
                "format": a.format,
            }
            if a.report_check:
                spec["report_check"] = a.report_check.strip()

        args = [
            "--add",
            "--video-dir", str(a.video_dir.resolve()),
            "--stage", stage,
            "--category", a.category,
            "--format", a.format,
            "--description", f"{a.issue.strip()} (evidence: {a.evidence.strip()})",
            "--title", a.prevent.strip(),
            "--issue", a.issue.strip(),
            "--evidence", a.evidence.strip(),
            "--prevent", a.prevent.strip(),
            "--enforce", enforce,
            "--target-agent", a.target_agent,
            "--check-json", json.dumps(spec, ensure_ascii=False),
        ]
        return mistake_logger.main(args)
    except Exception as exc:
        print(f"KQE BLOCKED: {exc}", file=sys.stderr)
        return 3


if __name__ == "__main__":
    raise SystemExit(main())
