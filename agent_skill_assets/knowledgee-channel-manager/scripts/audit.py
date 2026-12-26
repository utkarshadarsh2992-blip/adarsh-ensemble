#!/usr/bin/env python3
"""Build a read-only, coverage-first audit of normalized owner exports. Python 3.10+."""

import argparse
import csv
import hashlib
import json
import math
import os
import secrets
import shutil
from collections import Counter, defaultdict
from bisect import bisect_left
from datetime import datetime, timezone
from pathlib import Path
from statistics import median
import sys
from manager_core import normalize_platform

ROOT = Path(__file__).resolve().parent.parent / "templates"
KEY = ("platform", "account_id", "video_id")
TYPES = {"youtube": {"short", "long"}, "instagram": {"reel"}}
MODES = {"full_av", "partial_av", "frames", "transcript", "unavailable", "pending"}
MISSING = {"", "na", "n/a", "null", "none", "—", "-", "not available", "unknown"}
SCOPES = {"organic", "paid", "mixed", "unknown"}
NUMBERS = (
    "views engaged_views shown_in_feed stayed_pct impressions ctr_pct avg_watch_sec avg_viewed_pct intro30_pct reach viewers skip3_pct shares saves likes comments follows subscribers_gained nonfollower_pct watch_hours"
).split()
PERCENT = {"stayed_pct", "ctr_pct", "intro30_pct", "skip3_pct", "nonfollower_pct"}
COUNT = set(NUMBERS) - PERCENT - {"avg_watch_sec", "watch_hours", "avg_viewed_pct"}
YOUTUBE = {
    "engaged_views",
    "shown_in_feed",
    "stayed_pct",
    "impressions",
    "ctr_pct",
    "avg_viewed_pct",
    "intro30_pct",
    "subscribers_gained",
}
INSTAGRAM = {"reach", "viewers", "skip3_pct", "saves", "follows", "nonfollower_pct"}
NEEDS = {
    "short": [
        "views",
        "shown_in_feed",
        "stayed_pct",
        "engaged_views",
        "avg_viewed_pct",
        "shares",
        "subscribers_gained",
    ],
    "long": [
        "views",
        "impressions",
        "ctr_pct",
        "intro30_pct",
        "avg_viewed_pct",
        "watch_hours",
        "subscribers_gained",
    ],
    "reel": ["views", "skip3_pct", "avg_watch_sec", "shares", "saves", "follows"],
}
TIPS = {
    "shown_in_feed": (
        "Feed exposure",
        "Reach aur topic mix dekho; sirf views se hook ko blame mat karo.",
    ),
    "stayed_pct": (
        "Opening / scroll",
        "Pehle do second mein result dikhao; agla test sirf opening badle.",
    ),
    "impressions": (
        "Thumbnail exposure",
        "Browse, search aur suggested traffic ko alag check karo.",
    ),
    "ctr_pct": (
        "Packaging",
        "Ek accurate thumbnail concept test karo; title aur source mix stable rakho.",
    ),
    "intro30_pct": (
        "Opening promise",
        "Pehle 30 second mein thumbnail ka promise prove karo.",
    ),
    "avg_viewed_pct": (
        "Viewing depth",
        "Retention curve par sabse relevant dip se pehle ka shot dekho.",
    ),
    "skip3_pct": (
        "Opening / skip",
        "Intro se pehle visual proof lao aur 3-second skip rate dobara dekho.",
    ),
    "watch_depth_proxy_pct": (
        "Viewing depth proxy",
        "Pehla payoff kab aata hai? Same length ke edit mein use pehle test karo.",
    ),
    "reach": (
        "Unique reach",
        "Account eligibility aur non-follower discovery ko verify karo.",
    ),
    "viewers": (
        "Unique viewers",
        "Original platform aur cross-post traffic ka mix dekho.",
    ),
    "shares_per_1k_views": (
        "Shares per 1,000 views",
        "Ek relatable takeaway test karo; same-age shares per 1,000 views compare karo.",
    ),
    "shares_per_1k": (
        "Share intensity",
        "Ek specific, useful takeaway dikhao jo kisi ko bhejna aasaan ho.",
    ),
    "saves_per_1k": (
        "Save intensity",
        "Ek readable recap ya reference frame ko test karo.",
    ),
    "follows_per_1k": (
        "Follow conversion",
        "Payoff ke baad related next video ki clear promise test karo.",
    ),
    "subs_per_1k_views": (
        "Subscriber conversion",
        "Ek relevant follow-up ka short reason test karo.",
    ),
}


def need(ok, why):
    if not ok:
        raise ValueError(why)


def read(path, template, required):
    if path is None:
        return
    with (ROOT / template).open(encoding="utf8") as f:
        schema = next(csv.reader(f))
    with path.open(encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f)
        fields = reader.fieldnames or []
        need(
            len(fields) == len(set(fields)) and not set(fields) - set(schema),
            f"{path.name}: duplicate or unknown columns; map to {template}",
        )
        need(
            set(required) <= set(fields),
            f"{path.name}: missing columns {sorted(set(required) - set(fields))}",
        )
        for ln, row in enumerate(reader, 2):
            where = f"{path.name}:{ln}"
            need(
                None not in row and all(x is not None for x in row.values()),
                where + ": broken CSV row",
            )
            obj = {k: row.get(k, "").strip() for k in schema}
            if not any(obj.values()):
                continue
            need(all(obj[k] for k in required), where + ": blank required value")
            need(
                obj["platform"] in TYPES,
                where + ": platform must be youtube or instagram",
            )
            yield tuple(obj[k] for k in KEY), obj, where


def number(val, where, integer=False, limit=None):
    if val.lower() in MISSING:
        return None
    try:
        x = float(val)
    except ValueError:
        raise ValueError(f"{where}: normalize numbers first: {val!r}")
    need(
        math.isfinite(x)
        and x >= 0
        and (limit is None or x <= limit)
        and (not integer or x.is_integer()),
        where + ": invalid number, count or percentage",
    )
    return int(x) if integer else x


def instant(val, where):
    if val.lower() in MISSING:
        return None
    try:
        d = datetime.fromisoformat(val.replace("Z", "+00:00"))
    except ValueError:
        raise ValueError(where + ": expected ISO timestamp with UTC offset")
    need(d.tzinfo is not None, where + ": supply explicit timestamp offset")
    return d.astimezone(timezone.utc)


def get_data(args):
    catalog = {}
    shots = defaultdict(list)
    reviews = {}
    seen = set()
    for key, r, where in read(args.inventory, "inventory.csv", KEY + ("format",)):
        need(key not in catalog, where + ": duplicate catalog key")
        need(r["format"] in TYPES[key[0]], where + ": invalid platform/format pairing")
        r["duration_sec"] = number(r["duration_sec"], where + " duration")
        need(r["duration_sec"] != 0, where + ": zero duration")
        r["_published"] = instant(r["published_at"], where)
        catalog[key] = r
    need(catalog, "Empty inventory is not evidence of zero uploads")
    for key, s, where in read(
        args.snapshots,
        "snapshots.csv",
        KEY
        + (
            "window_end",
            "window_type",
            "visibility",
            "traffic",
            "definition",
            "source",
        ),
    ):
        need(
            key in catalog, where + ": snapshot not matched to inventory; reconcile IDs"
        )
        r = catalog[key]
        pub = r["_published"]
        end = instant(s["window_end"], where)
        need(
            end is not None and (pub is None or end >= pub),
            where + ": invalid reporting cut-off",
        )
        need(
            s["window_type"] in {"lifetime", "period", "unknown"},
            where + ": invalid window_type",
        )
        need(
            s["traffic"] in SCOPES and s["visibility"] in {"owner", "public"},
            where + ": invalid traffic or visibility",
        )
        need(
            (key, end) not in seen,
            where
            + ": duplicate observation; reconcile or run different scopes separately",
        )
        seen.add((key, end))
        s["_end"] = end
        s["_age"] = (end - pub).total_seconds() / 3600 if pub else None
        for field in NUMBERS:
            s[field] = number(
                s[field],
                where + " " + field,
                field in COUNT,
                100 if field in PERCENT else None,
            )
        forbidden = YOUTUBE if key[0] == "instagram" else INSTAGRAM
        need(
            not any(s[f] is not None for f in forbidden),
            where + ": platform-specific field on wrong platform",
        )
        if s["visibility"] == "public":
            need(
                not any(
                    s[f] is not None
                    for f in set(NUMBERS) - {"views", "likes", "comments", "shares"}
                ),
                where + ": private metrics require owner scope",
            )
        if r["format"] == "long":
            need(
                s["stayed_pct"] is None and s["shown_in_feed"] is None,
                where + ": Shorts feed metric on a long video",
            )
        if r["format"] == "reel":
            basis = (
                "viewers"
                if s["viewers"] is not None
                else "reach"
                if s["reach"] is not None
                else None
            )
            s["basis"] = basis
            if basis and s[basis] > 0:
                for field in ("shares", "saves", "follows"):
                    if s[field] is not None:
                        s[field + "_per_1k"] = 1000 * s[field] / s[basis]
            if r["duration_sec"] and s["avg_watch_sec"] is not None:
                s["watch_depth_proxy_pct"] = (
                    s["avg_watch_sec"] * 100 / r["duration_sec"]
                )
        elif s["views"]:
            for numerator, label in [
                ("subscribers_gained", "subs"),
                ("shares", "shares"),
            ]:
                if s[numerator] is not None:
                    s[label + "_per_1k_views"] = 1000 * s[numerator] / s["views"]
        shots[key].append(s)
    for key, r, where in read(args.reviews, "reviews.csv", KEY + ("mode",)):
        need(
            key in catalog and key not in reviews,
            where + ": duplicate or unknown review",
        )
        need(r["mode"] in MODES, where + ": invalid review mode")
        if r["mode"] not in ("unavailable", "pending"):
            need(
                all(r[f] for f in ("reference", "observation", "interval")),
                where + ": record source, time and observed detail",
            )
        reviews[key] = r
    for obs in shots.values():
        obs.sort(key=lambda s: s["_end"])
    return catalog, shots, reviews


def scope(s):
    return tuple(s[k] for k in ("traffic", "window_type", "definition", "visibility"))


def comparable(s):
    return (
        s
        and s["_age"] is not None
        and s["window_type"] == "lifetime"
        and s["traffic"] == "organic"
        and s["definition"].lower() not in MISSING
    )


def nearest(options, hours):
    if not options:
        return None
    if hours is None:
        return options[-1]
    valid = [
        o
        for o in options
        if o["_age"] is not None
        and o["window_type"] == "lifetime"
        and abs(o["_age"] - hours) <= 0.10 * hours + 1e-8
    ]
    return min(
        valid,
        key=lambda o: (abs(o["_age"] - hours), -o["_end"].timestamp()),
        default=None,
    )


def peer_set(key, video, target, catalog, history, index, hours):
    if not comparable(target) or not video["duration_sec"] or not video["_published"]:
        return []
    matches = []
    used = {video["creative_id"]} if video["creative_id"] else set()
    # Work backwards from publication, not from the last entry of the whole channel.
    pool = index[(*key[:2], video["format"])]
    before = bisect_left(pool, (video["_published"],))
    for i in range(before - 1, -1, -1):
        published, other = pool[i]
        x = catalog[other]
        days = (video["_published"] - published).total_seconds() / 86400
        if days > 180:
            break
        if (
            not x["duration_sec"]
            or not 0.75 <= x["duration_sec"] / video["duration_sec"] <= 4 / 3
        ):
            continue
        if x["creative_id"] in used:
            continue
        eligible = [
            s
            for s in history[other]
            if scope(s) == scope(target)
            and s["_end"] <= target["_end"]
            and s["views"] is not None
            and (hours is None or abs(s["_age"] - hours) <= 0.10 * hours + 1e-8)
        ]
        found = nearest(eligible, target["_age"])
        if found:
            matches.append((days, other[2], found))
            if x["creative_id"]:
                used.add(x["creative_id"])
        if len(matches) == 20:
            break
    return matches


def quant(xs, p):
    vals = sorted(xs)
    k = (len(vals) - 1) * p
    i = int(k)
    return vals[i] + (vals[min(i + 1, len(vals) - 1)] - vals[i]) * (k - i)


def rounded(x):
    return round(x, 4) if isinstance(x, float) else x


def compare_signals(video, obs, peers, min_count):
    order = {
        "short": [
            "shown_in_feed",
            "stayed_pct",
            "avg_viewed_pct",
            "shares_per_1k_views",
            "subs_per_1k_views",
        ],
        "long": [
            "impressions",
            "ctr_pct",
            "intro30_pct",
            "avg_viewed_pct",
            "shares_per_1k_views",
            "subs_per_1k_views",
        ],
        "reel": [
            "viewers" if obs.get("basis") == "viewers" else "reach",
            "skip3_pct",
            "watch_depth_proxy_pct",
            "shares_per_1k",
            "saves_per_1k",
            "follows_per_1k",
        ],
    }[video["format"]]
    info = []
    for field in order:
        if obs.get(field) is None:
            continue
        basis = obs.get("basis") if field.endswith("_per_1k") else None
        min_field = {"ctr_pct": "impressions", "stayed_pct": "shown_in_feed"}.get(
            field, basis or "views"
        )
        is_rate = field not in ("impressions", "shown_in_feed", "reach", "viewers")
        samples = [
            p[field]
            for _, _, p in peers
            if p.get(field) is not None
            and (not basis or p.get("basis") == basis)
            and (not is_rate or (p.get(min_field) or 0) >= 100)
        ]
        if len(samples) < min_count:
            continue
        value = obs[field]
        mid = median(samples)
        q1 = quant(samples, 0.25)
        q3 = quant(samples, 0.75)
        # A flag is only a relative signal. Rate denominators are not viewer probabilities.
        direction = "higher" if field == "skip3_pct" else "lower"
        weak = (
            (value > q3 and value - mid >= 3)
            if direction == "higher"
            else (
                value < q1
                and (mid - value >= 3 if field.endswith("_pct") else value < mid * 0.8)
            )
        )
        why = ""
        if field == "ctr_pct" and (obs.get("impressions") or 0) < 100:
            why = "registered impressions missing or thin"
        elif field == "stayed_pct" and (obs.get("shown_in_feed") or 0) < 100:
            why = "feed exposure missing or thin"
        elif basis and obs[basis] < 100:
            why = "unique exposure thin"
        elif is_rate and (obs.get(min_field) or 0) < 100:
            why = "limited exposure"
        info.append(
            dict(
                metric=field,
                value=rounded(value),
                median=rounded(mid),
                n=len(samples),
                q1=rounded(q1),
                q3=rounded(q3),
                basis=basis,
                weak_signal=bool(weak and not why),
                caution=why,
            )
        )
    return info


def analyze(args, key, row, catalog, history, reviews, index):
    obs = nearest(history[key], args.hours)
    rev = reviews.get(key, {"mode": "pending"})
    item = {k: v for k, v in row.items() if not k.startswith("_")}
    item.update(
        {
            "review": rev,
            "media_review": rev["mode"],
            "window_end": "",
            "age_h": None,
            "views": None,
            "peer_count": 0,
            "peer_median": None,
            "p90": None,
            "relative_views": None,
            "status": "no_snapshot",
            "signal": "",
            "evidence": "",
            "caution": [],
            "check_next": "Matching analytics window lao; video ka creative review alag karo.",
            "signals": [],
            "peers": [],
        }
    )
    if not obs:
        if history[key]:
            item["status"] = "no_matching_window"
        return item
    age = obs["_age"]
    views = obs["views"]
    fmt = row["format"]
    item.update(window_end=obs["window_end"], age_h=rounded(age), views=views)
    item["metrics"] = {
        k: rounded(v) for k, v in obs.items() if not k.startswith("_") and v is not None
    }
    item["missing"] = [k for k in NEEDS[fmt] if obs.get(k) is None]
    if fmt == "reel" and not obs.get("basis"):
        item["missing"].append("reach_or_viewers")
    if age is not None and age < 48:
        item["caution"].append("Data may still be processing; revisit after 48h.")
    if obs["visibility"] == "public":
        item["caution"].append("Public observations only; no private funnel diagnosis.")
    prev = [
        h
        for h in history[key]
        if h["_end"] < obs["_end"] and scope(h) == scope(obs) and h["views"] is not None
    ]
    if prev and views is not None and obs["window_type"] == "lifetime":
        elapsed = (obs["_end"] - prev[-1]["_end"]).total_seconds() / 3600
        delta = views - prev[-1]["views"]
        if delta < 0:
            item["caution"].append(
                "Views decreased: check revisions or counting scope; no velocity inferred."
            )
        else:
            item["movement"] = {
                "from": prev[-1]["window_end"],
                "elapsed_hours": rounded(elapsed),
                "net_views": delta,
                "views_per_hour": rounded(delta / elapsed),
            }
    peers = peer_set(key, row, obs, catalog, history, index, args.hours)
    n = len(peers)
    item["peer_count"] = n
    item["peers"] = [
        {
            "id": i,
            "age_h": rounded(p["_age"]),
            "views": p["views"],
            "window_end": p["window_end"],
        }
        for _, i, p in peers
    ]
    if n:
        vals = [p["views"] for _, _, p in peers]
        base = median(vals)
        p90 = quant(vals, 0.9)
        item.update(peer_median=base, p90=rounded(p90))
        if base and views is not None:
            item["relative_views"] = rounded(views / base)
    if views is None:
        status = "missing_views"
    elif not comparable(obs) or not row["duration_sec"]:
        status = "scope_not_comparable"
    elif age < 24:
        status = "early"
    elif n < args.min_peers:
        status = "thin_baseline"
    elif base < 50:
        status = "small_baseline"
    elif age < 48:
        status = "provisional"
    elif views >= base * args.breakout and views >= p90:
        status = "breakout_candidate"
    elif views >= base * 1.5:
        status = "above_usual"
    elif views < base * 0.70:
        status = "below_usual"
    else:
        status = "usual"
    item["status"] = status
    if status in {
        "missing_views",
        "scope_not_comparable",
        "early",
        "thin_baseline",
        "small_baseline",
        "provisional",
    }:
        item["check_next"] = {
            "missing_views": "Views unavailable hain, zero nahi. Owner report check karo.",
            "scope_not_comparable": "Original duration, publication time, organic scope aur cumulative window verify karo.",
            "early": "Abhi verdict mat do. Matched 24h aur 72h checkpoints compare karo.",
            "thin_baseline": "Same age, format aur length ke aur pehle ke uploads chahiye.",
            "small_baseline": "Chhoti baseline mein ratio unstable hai. Absolute counts aur creative review dikhao.",
            "provisional": "Early signal hai. 48–72h mein confirmed analytics dobara dekho.",
        }[status]
        return item
    if obs["visibility"] == "owner":
        item["signals"] = compare_signals(row, obs, peers, args.min_peers)
    weak = [s for s in item["signals"] if s["weak_signal"]]
    if status in ("breakout_candidate", "above_usual"):
        item["signal"] = "Winning cut: preserve"
        item["check_next"] = (
            "Live cut ko chhedo mat. Hook, proof aur payoff mein se repeatable choice note karo; next topic par test karo."
        )
        if weak:
            item["caution"].append(
                "High views but a weaker supporting metric: inspect quality separately, do not automatically recut."
            )
    elif weak:
        x = weak[0]
        k = x["metric"]
        item["signal"], item["check_next"] = TIPS[k]
        item["evidence"] = (
            f"{k}{' (' + x['basis'] + ')' if x['basis'] else ''}: {x['value']} vs median {x['median']} (n={x['n']})"
        )
        item["caution"].append(
            "Screening hypothesis, not a cause. Review the video and check traffic mix."
        )
    elif status == "below_usual":
        item["signal"] = "Cause unresolved"
        item["check_next"] = (
            "Pehle exposure, source mix aur audience data check karo; edit ko abhi blame mat karo."
        )
    else:
        item["check_next"] = (
            "Normal range. Ek useful creative choice record karo; bina evidence broad changes mat karo."
        )
    return item


def safe(val):
    if val is None:
        return ""
    if isinstance(val, str) and val.lstrip().startswith(("=", "+", "-", "@")):
        return "'" + val
    return val


def write_csv(file, fields, rows):
    with file.open("x", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=fields)
        w.writeheader()
        for row in rows:
            w.writerow({k: safe(row.get(k)) for k in fields})
        f.flush()
        os.fsync(f.fileno())


def _write_text_fsync(file, content):
    with file.open("x", encoding="utf8") as f:
        f.write(content)
        f.flush()
        os.fsync(f.fileno())


def _fsync_dir(directory):
    try:
        fd = os.open(str(directory), os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
    except OSError:
        pass


def plain(x):
    t = " ".join(str(x or "").split())
    return "".join(("\\" + c if c in r"\`*_{}[]()<>|!#" else c) for c in t)


def run(args):
    need(
        5 <= args.min_peers <= 20
        and 1.5 < args.breakout <= 1000
        and (args.hours is None or 0 < args.hours < 1e6),
        "Check --hours, --min-peers (5–20) or --breakout (>1.5)",
    )
    need(not args.out.exists(), "Use a new --out directory")
    catalog, history, reviews = get_data(args)
    index = defaultdict(list)
    for k, r in catalog.items():
        if r["_published"]:
            index[(*k[:2], r["format"])].append((r["_published"], k))
    for pool in index.values():
        pool.sort()
    result = [
        analyze(args, k, r, catalog, history, reviews, index)
        for k, r in catalog.items()
    ]
    totals = {
        "inventory": len(result),
        "matched_snapshots": sum(bool(r["window_end"]) for r in result),
        "review_modes": dict(Counter(r["media_review"] for r in result)),
        "outcomes": dict(Counter(r["status"] for r in result)),
    }
    groups = defaultdict(list)
    for v in result:
        groups[(v["platform"], v["account_id"], v["format"])].append(v)
    breakdown = []
    for (platform, account, fmt), items in groups.items():
        breakdown.append(
            dict(
                platform=platform,
                account_id=account,
                format=fmt,
                inventory=len(items),
                owner=sum(
                    v.get("metrics", {}).get("visibility") == "owner" for v in items
                ),
                public=sum(
                    v.get("metrics", {}).get("visibility") == "public" for v in items
                ),
                no_match=sum(not v["window_end"] for v in items),
                **{
                    mode: sum(v["media_review"] == mode for v in items)
                    for mode in sorted(MODES)
                },
            )
        )
    report = {
        "coverage": totals,
        "account_coverage": breakdown,
        "policy": {
            "hours": args.hours,
            "minimum_peers": args.min_peers,
            "breakout_multiplier": args.breakout,
            "limits": "Creator-relative screening; not platform labels or causal proof. Coverage equals the input inventory only.",
        },
        "videos": result,
    }
    out_dir = args.out.resolve()
    need(not out_dir.exists(), "Use a new --out directory")
    out_dir.parent.mkdir(parents=True, exist_ok=True)
    staging = out_dir.parent / f".staging-{out_dir.name}-{os.getpid()}-{secrets.token_hex(4)}"
    staging.mkdir(parents=False, exist_ok=False)
    try:
        _write_text_fsync(
            staging / "audit.json",
            json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False) + "\n",
        )
        rows = []
        for r in result:
            row = dict(r)
            row.update({k: v for k, v in r["review"].items() if k not in KEY})
            row["caution"] = "; ".join(row["caution"])
            row["missing"] = ", ".join(row.get("missing", []))
            rows.append(row)
            for field in ("source", "traffic", "visibility", "definition", "basis"):
                row[field] = r.get("metrics", {}).get(field, "")
        write_csv(staging / "coverage.csv", list(breakdown[0]), breakdown)
        fields = [
            *KEY,
            "format",
            "title",
            "url",
            "creative_id",
            "topic",
            "source",
            "traffic",
            "visibility",
            "definition",
            "basis",
            "published_at",
            "window_end",
            "age_h",
            "views",
            "peer_count",
            "peer_median",
            "relative_views",
            "status",
            "media_review",
            "reference",
            "signal",
            "evidence",
            "check_next",
            "interval",
            "observation",
            "other_explanation",
            "one_change",
            "success_metric",
            "missing",
            "caution",
        ]
        write_csv(staging / "scorecards.csv", fields, rows)
        write_csv(
            staging / "review_queue.csv",
            [*KEY, "format", "title", "media_review", "status", "check_next", "missing"],
            [x for x in rows if x["media_review"] != "full_av"],
        )
        lines = [
            "# Channel review | working evidence",
            "",
            f"Inventory: {totals['inventory']} · matching observations: {totals['matched_snapshots']} · full audiovisual reviews recorded: {totals['review_modes'].get('full_av', 0)}.",
            "",
            "Channel-relative screening only. A low view count does not explain why. Check the actual cut, audience and traffic before recommending changes.",
            "",
        ]
        for r in rows:
            lines += [
                f"## {plain(r['title'] or r['video_id'])}",
                f"{plain(r['platform'])} · {plain(r['account_id'])} · {plain(r['video_id'])} · {r['format']} · {r['status']} · {r['media_review']}",
                "",
            ]
            if r["views"] is not None:
                lines.append(
                    f"Views: {r['views']} · age (hours): {r['age_h'] if r['age_h'] is not None else 'unknown'} · eligible comparisons: {r['peer_count']} · median: {r['peer_median'] if r['peer_median'] is not None else '—'}."
                )
            if r["evidence"]:
                lines.append(plain(r["evidence"]))
            if r.get("source"):
                lines.append(
                    "Metrics: "
                    + plain(r["source"])
                    + " · "
                    + plain(r["window_end"])
                    + " · "
                    + plain(r["traffic"])
                    + " · "
                    + plain(r["visibility"])
                )
            if r.get("observation"):
                prefix = (
                    "Review note: "
                    if r["media_review"] in ("unavailable", "pending")
                    else "Observed at " + plain(r.get("interval")) + ": "
                )
                lines.append(prefix + plain(r["observation"]))
            if r.get("other_explanation"):
                lines.append("Alternative: " + plain(r["other_explanation"]))
            if r["caution"]:
                lines.append("Caution: " + plain(r["caution"]))
            lines.extend(["Next check: " + plain(r["check_next"]), ""])
            if r.get("one_change"):
                lines.extend(
                    [
                        "Test: "
                        + plain(r["one_change"])
                        + " · "
                        + plain(r.get("success_metric")),
                        "",
                    ]
                )
        _write_text_fsync(
            staging / "working-review.md",
            "\n\n".join(l for l in lines if l) + "\n",
        )
        artifact_names = [
            "audit.json",
            "coverage.csv",
            "scorecards.csv",
            "review_queue.csv",
            "working-review.md",
        ]
        marker = {
            "complete": True,
            "created_at": datetime.now(timezone.utc).isoformat(),
            "files": {
                name: hashlib.sha256((staging / name).read_bytes()).hexdigest()
                for name in artifact_names
            },
        }
        _write_text_fsync(
            staging / ".audit_complete.json",
            json.dumps(marker, ensure_ascii=False, indent=2) + "\n",
        )
        _fsync_dir(staging)
        need(not out_dir.exists(), "Use a new --out directory")
        os.rename(staging, out_dir)
        _fsync_dir(out_dir.parent)
    except Exception:
        shutil.rmtree(staging, ignore_errors=True)
        raise
    print(json.dumps(totals, ensure_ascii=False))


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("inventory", type=Path)
    cli.add_argument("--snapshots", type=Path)
    cli.add_argument("--reviews", type=Path)
    cli.add_argument("--out", required=True, type=Path)
    cli.add_argument(
        "--hours",
        type=float,
        help="Compare a specific cumulative checkpoint within ±10%%; otherwise latest observation",
    )
    cli.add_argument("--min-peers", type=int, default=8)
    cli.add_argument("--breakout", type=float, default=3)
    try:
        run(cli.parse_args())
    except (ValueError, KeyError, TypeError, OSError, csv.Error, OverflowError) as e:
        sys.exit(f"audit: {e}")
