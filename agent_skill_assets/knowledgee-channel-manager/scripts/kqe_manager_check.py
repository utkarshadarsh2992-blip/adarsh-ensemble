#!/usr/bin/env python3
"""Thin manager adapter delegating validation to central knowledgee-kqe (CM-01, CM-06, KQE-14)."""

import argparse
import sys
from pathlib import Path

from manager_core import resolve_kqe_scripts

FILES = ("brief", "seo_package", "learning_context")
REPORT = "kqe_manager_report.json"


def main(argv=None):
    p = argparse.ArgumentParser(description="Validate 01_brief handoff via central knowledgee-kqe.")
    p.add_argument("--video-dir", required=True, type=Path)
    p.add_argument("--skip-http", action="store_true", help="Skip live HTTP reference link checks.")
    p.add_argument("--retry", action="store_true", help="Run as explicit KQE retry.")
    a = p.parse_args(argv)

    try:
        resolve_kqe_scripts()
        import kqe_engine

        root = a.video_dir.resolve()
        return kqe_engine.run(root, "manager", retry=a.retry, skip_http=a.skip_http)
    except Exception as exc:
        print(f"KQE BLOCKED: {exc}", file=sys.stderr)
        return 3


if __name__ == "__main__":
    raise SystemExit(main())
