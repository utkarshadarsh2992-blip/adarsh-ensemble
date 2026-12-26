#!/usr/bin/env python3
"""Local, evidence-preserving creative review for one video export.

This tool inspects media metadata, optionally analyzes a supplied retention curve,
and samples labeled frames. It never fetches URLs, logs in, or invents analytics.
"""

from __future__ import annotations

import argparse
import csv
from fractions import Fraction
import json
import math
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

from manager_core import (
    SubprocessTimeoutError,
    duration_timeout,
    run_bounded_subprocess,
    save as atomic_save,
)


class ReviewError(Exception):
    pass


def run(
    cmd: list[str], *, capture: bool = True, timeout: float = 60.0
) -> subprocess.CompletedProcess[str]:
    try:
        return run_bounded_subprocess(
            cmd,
            timeout=timeout,
            capture_output=capture,
            text_mode=True,
            check=True,
        )
    except FileNotFoundError as exc:
        raise ReviewError(f"Required executable is unavailable: {cmd[0]}") from exc
    except SubprocessTimeoutError as exc:
        raise ReviewError(f"Command timed out ({cmd[0]}): {exc}") from exc
    except subprocess.CalledProcessError as exc:
        detail = (exc.stderr or "").strip().splitlines()[-1:]
        raise ReviewError(f"Command failed ({cmd[0]}): {' '.join(detail)}") from exc


def number(value: Any) -> float:
    try:
        result = float(value)
    except (TypeError, ValueError) as exc:
        raise ReviewError(f"Not a number: {value!r}") from exc
    if not math.isfinite(result):
        raise ReviewError(f"Non-finite number: {value!r}")
    return result


def probe(video: Path) -> dict[str, Any]:
    result = run(
        [
            "ffprobe",
            "-v",
            "error",
            "-print_format",
            "json",
            "-show_format",
            "-show_streams",
            str(video),
        ],
        timeout=30.0,
    )
    try:
        data = json.loads(result.stdout)
    except json.JSONDecodeError as exc:
        raise ReviewError("ffprobe returned invalid JSON") from exc
    fmt = data.get("format") or {}
    duration = number(fmt.get("duration"))
    if duration <= 0:
        raise ReviewError("Video duration is missing or not positive")
    streams: list[dict[str, Any]] = []
    for stream in data.get("streams", []):
        kind = stream.get("codec_type")
        item: dict[str, Any] = {"type": kind, "index": stream.get("index")}
        for key in (
            "codec_name",
            "codec_long_name",
            "profile",
            "pix_fmt",
            "width",
            "height",
            "sample_rate",
            "channels",
            "channel_layout",
            "bit_rate",
            "nb_frames",
        ):
            if key in stream:
                item[key] = stream[key]
        if kind == "video" and stream.get("r_frame_rate"):
            item["frame_rate"] = stream["r_frame_rate"]
        streams.append(item)
    if not any(item["type"] == "video" for item in streams):
        raise ReviewError(
            "No video stream; provide the published picture, not audio alone"
        )
    return {
        "duration_sec": duration,
        "format_name": fmt.get("format_name"),
        "size_bytes": int(fmt["size"]) if str(fmt.get("size", "")).isdigit() else None,
        "bit_rate": fmt.get("bit_rate"),
        "streams": streams,
    }


def parse_curve(
    path: Path, duration: float
) -> tuple[list[dict[str, float]], dict[str, Any]]:
    if not path.is_file():
        raise ReviewError(f"Curve file does not exist: {path}")
    with path.open(newline="", encoding="utf-8-sig") as handle:
        rows = list(csv.reader(handle))
    rows = [row for row in rows if any(cell.strip() for cell in row)]
    if not rows:
        raise ReviewError("Curve is empty; expected header second,retention_pct")
    header = [cell.strip() for cell in rows[0]]
    if header != ["second", "retention_pct"]:
        raise ReviewError("Curve header must be exactly: second,retention_pct")
    points: list[dict[str, float]] = []
    previous = None
    for line_no, row in enumerate(rows[1:], 2):
        if len(row) != 2:
            raise ReviewError(f"Curve line {line_no}: expected exactly two columns")
        second, retention = number(row[0].strip()), number(row[1].strip())
        if second < 0 or second > duration + 1e-6:
            raise ReviewError(
                f"Curve line {line_no}: second {second:g} is outside video range 0..{duration:.6f}"
            )
        if retention < 0:
            raise ReviewError(f"Curve line {line_no}: retention_pct cannot be negative")
        if previous is not None and second <= previous:
            raise ReviewError(
                f"Curve line {line_no}: seconds must be strictly ascending"
            )
        points.append({"second": second, "retention_pct": retention})
        previous = second
    if not points:
        raise ReviewError("Curve has no data rows")
    warnings: list[str] = []
    if abs(points[0]["second"]) > 1e-6:
        warnings.append("first sample is not at second 0; no value was invented")
    if points[-1]["second"] < duration - 1e-3:
        warnings.append("last sample is before the exact video end; tail is unmeasured")
    intervals: list[dict[str, Any]] = []
    for left, right in zip(points, points[1:]):
        length = right["second"] - left["second"]
        delta = right["retention_pct"] - left["retention_pct"]
        intervals.append(
            {
                "start_second": left["second"],
                "end_second": right["second"],
                "length_sec": length,
                "start_retention_pct": left["retention_pct"],
                "end_retention_pct": right["retention_pct"],
                "delta_pp": delta,
                "rate_pp_per_sec": delta / length,
                "direction": "drop" if delta < 0 else "rise" if delta > 0 else "flat",
            }
        )
    drops = sorted(
        (item for item in intervals if item["delta_pp"] < 0),
        key=lambda x: x["delta_pp"],
    )[:10]
    rises = sorted(
        (item for item in intervals if item["delta_pp"] > 0),
        key=lambda x: x["delta_pp"],
        reverse=True,
    )[:10]
    return points, {
        "source": str(path),
        "header": ["second", "retention_pct"],
        "duration_sec_checked_against": duration,
        "point_count": len(points),
        "range_valid": True,
        "warnings": warnings,
        "largest_drops": drops,
        "largest_rises": rises,
    }


def parse_times(raw: str | None, duration: float) -> list[float]:
    if not raw:
        return []
    values: list[float] = []
    for token in raw.split(","):
        token = token.strip()
        if not token:
            continue
        value = number(token)
        if value < 0 or value > duration + 1e-6:
            raise ReviewError(
                f"Manual time {value:g} is outside video range 0..{duration:.6f}"
            )
        values.append(min(value, duration))
    return sorted(set(round(value, 6) for value in values))


def add_time(bucket: list[float], value: float, duration: float) -> None:
    if 0 <= value <= duration:
        bucket.append(round(min(value, duration), 3))


def sample_plan(
    duration: float, manual: list[float], curve_meta: dict[str, Any] | None
) -> dict[str, list[float]]:
    opening: list[float] = []
    for value in (0, 0.25, 0.5, 0.75, 1, 1.5, 2, 3):
        add_time(opening, value, duration)
    ending: list[float] = []
    for value in (duration - 3, duration - 2, duration - 1, duration - 0.5, duration):
        add_time(ending, value, duration)
    groups: dict[str, list[float]] = {
        "opening": opening,
        "manual": list(manual),
        "ending": ending,
    }
    event_times: list[float] = []
    if curve_meta:
        events = curve_meta["largest_drops"][:6] + curve_meta["largest_rises"][:4]
        for event in events:
            start, end = event["start_second"], event["end_second"]
            lead = max(0.5, min(2.0, (end - start) * 0.5))
            for value in (start - lead, start, (start + end) / 2, end, end + lead):
                add_time(event_times, value, duration)
    groups["curve_events"] = sorted(set(event_times))
    if duration > 10:
        groups["body"] = [round(duration * i / 10, 3) for i in range(1, 10)]
    if duration > 60:
        groups["opening"] += [5, 10, 15, 20, 30, 45, 60]
    for key in groups:
        groups[key] = sorted(set(groups[key]))
    return groups


def safe_label(value: str) -> str:
    return re.sub(r"[^A-Za-z0-9_.-]+", "_", value).strip("_") or "group"


def extract_frames(video, out, plan, media):
    if shutil.which("ffmpeg") is None:
        raise ReviewError("Required executable is unavailable: ffmpeg")
    duration = media["duration_sec"]
    stream = next(s for s in media["streams"] if s["type"] == "video")
    try:
        frame_step = float(1 / Fraction(stream["frame_rate"]))
    except (ValueError, ZeroDivisionError, KeyError):
        frame_step = 1 / 30
    frames = []
    for group, times in plan.items():
        if not times:
            continue
        group_dir = out / "frames" / safe_label(group)
        group_dir.mkdir(parents=True, exist_ok=False)
        for index, requested in enumerate(times, 1):
            dest = group_dir / f"{index:04d}_target_{requested:.3f}.png"
            # Duration is an exclusive bound. FFmpeg may return success with no PNG at EOF.
            candidate = min(requested, max(0, duration - 1.25 * frame_step))
            attempts = [candidate]
            if duration - requested < 2:
                attempts.extend(
                    max(0, min(candidate, duration - d))
                    for d in (2.5 * frame_step, 0.25, 1, 2)
                )
            effective = None
            for seek in dict.fromkeys(attempts):
                prefix = [
                    "ffmpeg",
                    "-nostdin",
                    "-y",
                    "-hide_banner",
                    "-loglevel",
                    "info",
                    "-ss",
                    f"{seek:.7f}",
                    "-copyts",
                    "-start_at_zero",
                    "-i",
                    str(video),
                    "-map",
                    "0:v:0",
                    "-an",
                    "-frames:v",
                    "1",
                    "-fps_mode",
                    "passthrough",
                    "-vf",
                ]
                base = "showinfo,scale=512:-2"
                label = (
                    ",drawtext=fontsize=18:fontcolor=white:box=1:boxcolor=black@0.72:"
                    + "x=10:y=10:text='%{pts} s - "
                    + group
                    + "'"
                )
                labeled = True
                try:
                    log = run(prefix + [base + label, str(dest)], timeout=40.0).stderr
                except ReviewError:
                    labeled = False
                    log = run(prefix + [base, str(dest)], timeout=40.0).stderr
                if not dest.is_file() or not dest.stat().st_size:
                    continue
                pts = re.search(
                    r"\bn:\s*0\s+pts:\s*[-+]?\d+\s+pts_time:\s*([-+.\deE]+)", log
                )
                if not pts:
                    raise ReviewError(
                        f"No decodable timestamp for {group} at {requested}s"
                    )
                effective = number(pts.group(1))
                break
            if effective is None:
                raise ReviewError(
                    f"No frame decoded near {requested:g}s. Check the video track length and timebase."
                )
            frames.append(
                {
                    "group": group,
                    "index": index,
                    "requested_second": requested,
                    "effective_second": effective,
                    "labeled": labeled,
                    "path": str(dest),
                }
            )
    return frames


def make_sheets(out: Path, plan: dict[str, list[float]]) -> list[str]:
    sheets: list[str] = []
    for group, times in plan.items():
        if not times:
            continue
        group_dir = out / "frames" / safe_label(group)
        inputs = sorted(group_dir.glob("*.png"))
        if not inputs:
            continue
        columns = 3
        rows = max(1, math.ceil(min(len(inputs), 12) / columns))
        sheet = out / f"contact_{safe_label(group)}_%02d.jpg"
        cmd = [
            "ffmpeg",
            "-y",
            "-loglevel",
            "error",
            "-pattern_type",
            "glob",
            "-framerate",
            "1",
            "-i",
            str(group_dir / "*.png"),
            "-vf",
            f"scale=330:-2,tile={columns}x{rows}:padding=6:margin=6",
            "-q:v",
            "3",
            str(sheet),
        ]
        try:
            sheet_timeout = duration_timeout(len(inputs) * 2.0, floor=60.0, factor=1.0, ceiling=300.0)
            run(cmd, timeout=sheet_timeout)
            created = sorted(out.glob(f"contact_{safe_label(group)}_*.jpg"))
            if len(created) == 1:
                created = [created[0].rename(out / f"contact_{safe_label(group)}.jpg")]
            sheets.extend(str(f) for f in created if f.stat().st_size)
        except ReviewError:
            # Individual labeled frames and frames.csv remain the reliable fallback.
            continue
    return sheets


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Review one local video export without inventing platform analytics."
    )
    parser.add_argument("video", type=Path)
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument(
        "--curve", type=Path, help="CSV with exact header second,retention_pct"
    )
    parser.add_argument("--times", help="comma-separated manual frame times in seconds")
    args = parser.parse_args()
    if not args.video.is_file():
        parser.error(f"video does not exist: {args.video}")
    try:
        if args.out.exists():
            raise ReviewError("Use a new --out directory; never mix two reviews")
        args.video = args.video.resolve()
        args.out = args.out.resolve()
        media = probe(args.video)
        duration = media["duration_sec"]
        manual = parse_times(args.times, duration)
        curve_points = None
        curve_meta = None
        if args.curve:
            curve_points, curve_meta = parse_curve(args.curve, duration)
        plan = sample_plan(duration, manual, curve_meta)
        args.out.mkdir(parents=True, exist_ok=False)
        frames = extract_frames(args.video, args.out, plan, media)
        sheets = make_sheets(args.out, plan)
        manifest: dict[str, Any] = {
            "contract": "creative-review-local-v1",
            "video": str(args.video.resolve()),
            "media": media,
            "evidence_scope": {
                "frames_sampled": True,
                "normal_speed_viewed": False,
                "audio_listened": False,
                "platform_metrics_accessed": False,
                "note": "Frames and supplied curve only; run a normal-speed watch/listen where accessible.",
            },
            "manual_times_sec": manual,
            "curve": curve_meta,
            "curve_points": curve_points,
            "sample_plan": plan,
            "frames": frames,
            "contact_sheets": sheets,
        }
        atomic_save(args.out / "review.json", manifest)
        import io
        buf = io.StringIO()
        writer = csv.DictWriter(
            buf,
            fieldnames=[
                "group",
                "index",
                "requested_second",
                "effective_second",
                "labeled",
                "path",
            ],
        )
        writer.writeheader()
        writer.writerows(frames)
        atomic_save(args.out / "frames.csv", buf.getvalue())
        print(
            json.dumps(
                {
                    "out": str(args.out.resolve()),
                    "duration_sec": duration,
                    "frames": len(frames),
                    "contact_sheets": sheets,
                    "curve": bool(curve_meta),
                    "normal_speed_viewed": False,
                    "audio_listened": False,
                },
                indent=2,
            )
        )
        return 0
    except (ReviewError, OSError, ValueError, csv.Error) as exc:
        print(f"review.py: error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
