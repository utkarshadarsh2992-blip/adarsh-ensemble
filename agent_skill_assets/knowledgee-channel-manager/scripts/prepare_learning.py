#!/usr/bin/env python3
"""Read comparable historical audits and confirmed mistakes before drafting a brief."""

import argparse
import re
from collections import defaultdict
from pathlib import Path

from manager_core import FORMATS, digest, load, lock, logs, require, save, shared, text

DIP = re.compile(r"\b(?:dip|drop(?:[- ]off)?|decline|gira|giri|girawat)\b", re.IGNORECASE)
STAMP = re.compile(
    r"^(?:(\d{1,3}):([0-5]\d)|(\d+)\s*(?:s|sec|seconds?))(?=\s|[-–—]|$)", re.IGNORECASE
)


def _matches_format(item, fmt):
    if item["format"] not in ("all", fmt):
        return False
    scope = item.get("applies_to")
    if scope is None and isinstance(item.get("check"), dict):
        scope = item["check"].get("applies_to")
    if isinstance(scope, dict) and isinstance(scope.get("formats"), list) and scope["formats"]:
        fmts = {str(f).strip().lower() for f in scope["formats"]}
        if "all" not in fmts and fmt not in fmts:
            return False
    return True


def context(video, fmt, account, init=False):
    require(fmt in FORMATS and text(account), "invalid format/account")
    folder = shared(video)
    # Ensure shared logs exist when --init is requested
    logs(folder, init)
    from manager_core import resolve_kqe_scripts
    import sys
    kqe_scripts = resolve_kqe_scripts()
    if str(kqe_scripts) not in sys.path:
        sys.path.insert(0, str(kqe_scripts))
    from checks.manager_check import compute_learning_context
    return compute_learning_context(Path(video), fmt, account)

def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("video", type=Path)
    p.add_argument("--format", choices=FORMATS, required=True)
    p.add_argument("--account-id", required=True)
    a = p.parse_args()
    video = a.video.resolve()
    try:
        with lock(shared(video)):
            data = context(video, a.format, a.account_id, True)
            save(video / "01_brief/learning_context.json", data)
            print(
                f"{len(data['audits'])} audits; {data['matched_uploads']} matching uploads; {len(data['learning_constraints'])} required constraints. Read learning_context.json before drafting."
            )
    except (OSError, ValueError) as e:
        p.error(str(e))


if __name__ == "__main__":
    main()
