#!/usr/bin/env python3
"""Prepare evidence for mapped local uploads; retain coverage, not a claim of playback."""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import os
import sys
from collections import Counter
from pathlib import Path
from tempfile import NamedTemporaryFile

sys.dont_write_bytecode = True
from audit import KEY, get_data, need, read, safe
from manager_core import (
    SubprocessTimeoutError,
    duration_timeout,
    fsync_dir,
    run_bounded_subprocess,
)
from review import ReviewError, probe

SAMPLER = Path(__file__).resolve().with_name("review.py")
FIELDS = [
    *KEY,
    "format",
    "title",
    "status",
    "duration_sec",
    "frame_count",
    "report",
    "note",
]
MARKER = "knowledgee-local-evidence-v1"


def local(base, raw):
    path = Path(raw)
    need(
        not path.is_absolute() and "://" not in raw,
        "Use relative local file paths under the media CSV directory",
    )
    file = (base / path).resolve()
    need(file.is_relative_to(base), "Media path outside authorized job folder")
    need(file.is_file(), f"File not found: {raw}")
    return file


def stamp(path):
    s = path.stat()
    return (str(path), s.st_size, s.st_mtime_ns)


def save(out, rows):
    # Atomic progress snapshot so an interrupted run can resume without treating gaps as done.
    name = None
    try:
        with NamedTemporaryFile(
            mode="w", dir=out, delete=False, encoding="utf-8-sig", newline=""
        ) as temp:
            name = temp.name
            writer = csv.DictWriter(temp, fieldnames=FIELDS)
            writer.writeheader()
            for row in rows:
                writer.writerow({k: safe(row.get(k)) for k in FIELDS})
            temp.flush()
            os.fsync(temp.fileno())
        Path(name).replace(out / "sampling.csv")
        fsync_dir(out)
    finally:
        if name:
            Path(name).unlink(missing_ok=True)


def valid_report(path, video):
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf8"))
        if data["video"] != str(video) or not data["frames"]:
            return None
        paths = [Path(item["path"]) for item in data["frames"]]
        if all(
            p.is_file() and p.stat().st_size and p.resolve().is_relative_to(path.parent)
            for p in paths
        ):
            return data
    except (OSError, ValueError, KeyError, TypeError):
        pass
    return None


def run(args):
    need(args.limit is None or args.limit > 0, "--limit must be positive")
    catalog, _, _ = get_data(
        argparse.Namespace(inventory=args.inventory, snapshots=None, reviews=None)
    )
    mapping = {}
    for key, item, where in read(args.media, "media.csv", KEY + ("video_file",)):
        need(
            key in catalog and key not in mapping,
            where + ": duplicate or unlisted video",
        )
        mapping[key] = item
    base = args.media.resolve().parent
    out = args.out.resolve()
    token = out / "batch.json"
    identity = {
        "type": MARKER,
        "inventory": str(args.inventory.resolve()),
        "media": str(args.media.resolve()),
    }
    if args.resume:
        need(
            token.is_file()
            and json.loads(token.read_text(encoding="utf8")) == identity,
            "Resume with the same manifest and a valid batch folder",
        )
    else:
        need(
            not out.exists(),
            "Use a new --out folder or --resume for a matching prior job",
        )
        out.mkdir(parents=True)
        token.write_text(json.dumps(identity) + "\n", encoding="utf8")
    rows = []
    for key, info in catalog.items():
        row = {k: info[k] for k in (*KEY, "format", "title")}
        row["status"] = "pending" if key in mapping else "not_mapped"
        rows.append(row)
    save(out, rows)
    processed = 0
    for key, row in zip(catalog, rows):
        if key not in mapping:
            continue
        entry = mapping[key]
        try:
            video = local(base, entry["video_file"])
            curve = local(base, entry["curve_file"]) if entry["curve_file"] else None
            fingerprint = [
                key,
                stamp(video),
                stamp(curve) if curve else None,
                entry["times"],
                stamp(SAMPLER),
            ]
            name = (
                "clip-"
                + hashlib.sha256(json.dumps(fingerprint).encode()).hexdigest()[:24]
            )
            folder = out / name
            need(not folder.is_symlink(), "Invalid output link")
            report = folder / "review.json"
            cached = valid_report(report, video) if args.resume else None
            if not cached and args.limit and processed >= args.limit:
                continue
            if not cached:
                processed += 1
            seconds = (
                cached["media"]["duration_sec"]
                if cached
                else probe(video)["duration_sec"]
            )
            row["duration_sec"] = seconds
            expected = catalog[key]["duration_sec"]
            if expected and abs(expected - seconds) > max(
                0.5, min(1.0, expected * 0.01)
            ):
                row.update(
                    status="check_version",
                    note=f"Inventory {expected:g}s; file {seconds:g}s. Confirm this exact cut and curve.",
                )
            else:
                if not cached:
                    # Keep interrupted attempts rather than overwriting or mixing their evidence.
                    if folder.exists():
                        n = 1
                        while (out / f"{name}-incomplete-{n}").exists():
                            n += 1
                        folder.rename(out / f"{name}-incomplete-{n}")
                    cmd = [
                        sys.executable,
                        "-B",
                        str(SAMPLER),
                        str(video),
                        "--out",
                        str(folder),
                    ]
                    if curve:
                        cmd += ["--curve", str(curve)]
                    if entry["times"]:
                        cmd += ["--times", entry["times"]]
                    clip_timeout = duration_timeout(seconds, floor=90.0, factor=4.0, ceiling=1800.0)
                    result = run_bounded_subprocess(cmd, timeout=clip_timeout, capture_output=True, text_mode=True)
                    need(
                        result.returncode == 0,
                        result.stderr.strip()[-350:] or "Sampling failed",
                    )
                    cached = valid_report(report, video)
                    need(cached, "Missing media evidence after extraction")
                row.update(
                    status="frames_ready",
                    frame_count=len(cached["frames"]),
                    report=str(report.relative_to(out)),
                    note="Samples only. Inspect the footage; record actual review separately.",
                )
        except (OSError, ValueError, KeyError, ReviewError, SubprocessTimeoutError) as exc:
            row.update(status="blocked", note=str(exc))
        if processed and (processed % 5 == 0 or row["status"] != "frames_ready"):
            save(out, rows)
        print(f"{row['status']} | {json.dumps(key, ensure_ascii=False)}", flush=True)
    save(out, rows)
    print(
        json.dumps(
            {
                "inventory": len(rows),
                "results": dict(Counter(r["status"] for r in rows)),
                "new_attempts": processed,
                "full_playback_claimed": False,
            }
        )
    )


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("inventory", type=Path)
    cli.add_argument("media", type=Path)
    cli.add_argument("--out", type=Path, required=True)
    cli.add_argument(
        "--limit",
        type=int,
        help="Maximum new local sampling attempts; remaining items stay pending",
    )
    cli.add_argument(
        "--resume",
        action="store_true",
        help="Continue a matching private batch with verified existing frames",
    )
    try:
        run(cli.parse_args())
    except (ValueError, KeyError, OSError, csv.Error, TypeError) as error:
        sys.exit(f"batch_review: {error}")
