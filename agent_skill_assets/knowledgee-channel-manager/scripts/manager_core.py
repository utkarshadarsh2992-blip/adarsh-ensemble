"""Shared private workspace I/O. No platform credentials or publishing functions."""

import contextlib
from datetime import datetime, timezone
import fcntl
import hashlib
import json
import math
import os
import re
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path

FORMATS = {"reels": "reel", "shorts": "short", "long_form": "long"}
AGENTS = ("agent1", "agent2", "agent3", "agent4")
STAGE_TO_AGENT = {"manager": "agent1", "script": "agent2", "visual": "agent3", "video": "agent4"}
AGENT_TO_STAGE = {v: k for k, v in STAGE_TO_AGENT.items()}
ID = re.compile(r"[A-Za-z0-9_.:-]{1,100}")
DEFAULT_LOCK_TIMEOUT = 15.0


def _import_kqe_paths():
    env = os.environ.get("KQE_ROOT")
    candidates = []
    if env:
        ep = Path(env).resolve()
        candidates.extend([ep / "scripts", ep])
    candidates.append(Path(__file__).resolve().parents[2] / "knowledgee-kqe" / "scripts")
    for c in candidates:
        if (c / "kqe_paths.py").is_file():
            if str(c) not in sys.path:
                sys.path.insert(0, str(c))
            break
    import kqe_paths
    return kqe_paths


_kqe_paths = _import_kqe_paths()
LockTimeoutError = _kqe_paths.LockTimeoutError
SubprocessTimeoutError = _kqe_paths.SubprocessTimeoutError
duration_timeout = _kqe_paths.duration_timeout
normalize_platform = _kqe_paths.normalize_platform
acquire_lock = _kqe_paths.acquire_lock


def run_bounded_subprocess(
    argv,
    *,
    timeout,
    capture_output=True,
    text_mode=True,
    cwd=None,
    env=None,
    check=False,
):
    return _kqe_paths.run_bounded_subprocess(
        argv,
        timeout=timeout,
        capture_output=capture_output,
        text=text_mode,
        cwd=cwd,
        env=env,
        check=check,
    )


def fsync_dir(directory):
    try:
        fd = os.open(str(directory), os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
    except OSError:
        pass


def resolve_kqe_scripts():
    """Locate sibling or KQE_ROOT knowledgee-kqe/scripts directory."""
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


VALID_STATUSES = ("active", "inactive")


def _agent_from_record(rec):
    raw_st = rec.get("stage")
    if raw_st is not None and str(raw_st).strip():
        st = str(raw_st).strip().lower()
        require(st in STAGE_TO_AGENT, f"unknown stage: {raw_st!r}")
        return STAGE_TO_AGENT[st]
    ta = rec.get("target_agent")
    if isinstance(ta, int) and 1 <= ta <= 4:
        return f"agent{ta}"
    if isinstance(ta, str):
        s = ta.strip().lower()
        if s in ("1", "2", "3", "4"):
            return f"agent{s}"
        if s in AGENTS:
            return s
        if s in STAGE_TO_AGENT:
            return STAGE_TO_AGENT[s]
    return "agent1"


def text(x):
    return isinstance(x, str) and bool(x.strip())


def require(ok, message):
    if not ok:
        raise ValueError(message)


def unique_keys(pairs):
    out = {}
    for key, value in pairs:
        require(key not in out, f"duplicate JSON field: {key}")
        out[key] = value
    return out


def load(path, kind=dict):
    data = json.loads(
        path.read_text(encoding="utf-8-sig"), object_pairs_hook=unique_keys
    )
    expected = kind.__name__ if isinstance(kind, type) else "/".join(k.__name__ for k in kind)
    require(isinstance(data, kind), f"{path.name}: expected {expected}")
    json.dumps(data, ensure_ascii=False, allow_nan=False).encode("utf8")
    return data


def digest(data):
    return hashlib.sha256(
        json.dumps(data, sort_keys=True, ensure_ascii=False, allow_nan=False).encode()
    ).hexdigest()


def save(path, data):
    content = (
        data
        if isinstance(data, str)
        else json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False) + "\n"
    )
    path.parent.mkdir(parents=True, exist_ok=True)
    temp_name = None
    try:
        with tempfile.NamedTemporaryFile(
            "w", dir=path.parent, encoding="utf8", delete=False
        ) as temp:
            temp_name = temp.name
            temp.write(content)
            temp.flush()
            os.fsync(temp.fileno())
        os.replace(temp_name, path)
        fsync_dir(path.parent)
    finally:
        if temp_name:
            Path(temp_name).unlink(missing_ok=True)


@contextlib.contextmanager
def lock(folder, timeout=DEFAULT_LOCK_TIMEOUT, poll=0.05):
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    deadline = time.monotonic() + max(0.0, float(timeout))
    with (folder / ".manager.lock").open("a") as f:
        while True:
            try:
                fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    raise LockTimeoutError(
                        f"Timed out after {timeout:g}s waiting for lock {folder / '.manager.lock'}"
                    )
                time.sleep(min(poll, max(0.005, deadline - time.monotonic())))
        try:
            yield
        finally:
            fcntl.flock(f, fcntl.LOCK_UN)


def archive_packet(packet_path, *, remove_source=False):
    """Archive an existing approval packet immutably under 05_approval/archive/."""
    packet_path = Path(packet_path)
    if not packet_path.is_file() or packet_path.is_symlink():
        return None
    raw = packet_path.read_bytes()
    h12 = hashlib.sha256(raw).hexdigest()[:12]
    ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    archive_dir = packet_path.parent / "archive"
    archive_dir.mkdir(parents=True, exist_ok=True)
    dest = archive_dir / f"packet_{ts}_{h12}.md"
    counter = 1
    while dest.exists():
        if dest.read_bytes() == raw:
            if remove_source:
                packet_path.unlink(missing_ok=True)
            return dest
        dest = archive_dir / f"packet_{ts}_{h12}_{counter}.md"
        counter += 1
    save(dest, raw.decode("utf-8"))
    if remove_source:
        packet_path.unlink(missing_ok=True)
    return dest


def replay_mistake_journal(folder):
    """Replay any pending central KQE .mistakes_transaction.json before reading registries."""
    folder = Path(folder)
    tx = folder / ".mistakes_transaction.json"
    if not tx.exists():
        return False
    data = load(tx)
    raw_m = data.get("mistakes") if isinstance(data, dict) else None
    raw_r = data.get("rules") if isinstance(data, dict) else None
    if isinstance(raw_m, list) and isinstance(raw_r, list):
        require(
            all(isinstance(x, dict) for x in raw_m)
            and all(isinstance(x, dict) for x in raw_r),
            "corrupt .mistakes_transaction.json; stop for human review",
        )
        save(folder / "mistake_log.json", {"mistakes": raw_m})
        save(folder / "custom_checks.json", {"rules": raw_r})
    elif isinstance(raw_m, dict) and isinstance(raw_r, dict):
        save(folder / "mistake_log.json", raw_m)
        save(folder / "custom_checks.json", raw_r)
    else:
        raise ValueError("corrupt .mistakes_transaction.json; stop for human review")
    tx.unlink(missing_ok=True)
    return True


def shared(video):
    return video.parent / "shared"


def logs(folder, init=False):
    replay_mistake_journal(folder)
    paths = [folder / n for n in ("mistake_log.json", "custom_checks.json")]
    if init and not any(p.exists() for p in paths):
        save(paths[0], {"mistakes": []})
        save(paths[1], {"rules": []})
    raw_m = load(paths[0], (list, dict))
    raw_r = load(paths[1], (list, dict))
    is_central_list = (
        isinstance(raw_m, list) and isinstance(raw_r, list)
        and (any(isinstance(m, dict) and "mistake_id" in m for m in raw_m)
             or any(isinstance(r, dict) and "rule_id" in r for r in raw_r))
    )
    if isinstance(raw_m, dict) or isinstance(raw_r, dict) or is_central_list:
        # Lossless central knowledgee-kqe shared store adapter (CM-02):
        # preserves mistake_id, rule_id, stage->agent mapping, check.message, format, category, and active status filtering.
        m_list = raw_m.get("mistakes", []) if isinstance(raw_m, dict) else raw_m
        r_list = raw_r.get("rules", []) if isinstance(raw_r, dict) else raw_r
        require(isinstance(m_list, list) and isinstance(r_list, list), "invalid central KQE mistake/rule store")
        rules_by_id = {}
        for r in r_list:
            require(isinstance(r, dict), "invalid central KQE rule record")
            rid = str(r.get("rule_id") or r.get("id") or "").strip()
            require(bool(rid), "missing rule_id in central KQE store")
            require(rid not in rules_by_id, f"duplicate rule_id: {rid}")
            rules_by_id[rid] = r
        active_rule_ids = {
            rid for rid, r in rules_by_id.items() if r.get("status", "active") == "active"
        }
        norm_m, norm_r = [], []
        seen_mids = set()
        for m in m_list:
            require(isinstance(m, dict), "invalid central KQE mistake record")
            mid = str(m.get("mistake_id") or m.get("id") or "").strip()
            require(bool(mid), "missing mistake_id in central KQE store")
            require(mid not in seen_mids, f"duplicate mistake_id: {mid}")
            seen_mids.add(mid)
            m_status = m.get("status", "active")
            require(m_status in VALID_STATUSES, f"unknown mistake status: {m_status!r}")
            if m_status != "active":
                continue
            rid = str(m.get("rule_id") or "")
            if rid and rid not in active_rule_ids:
                continue
            linked_rule = rules_by_id.get(rid, {})
            linked_spec = linked_rule.get("check") if isinstance(linked_rule.get("check"), dict) else {}
            agent = _agent_from_record(m)
            raw_cat = m.get("category")
            cat = raw_cat.strip().lower() if isinstance(raw_cat, str) and raw_cat.strip() else "production"
            fmt = str(m.get("format") or linked_rule.get("format") or linked_spec.get("format") or "all").strip().lower()
            require(fmt in (*FORMATS, "all"), f"unknown mistake format: {fmt!r}")
            prevent_val = (
                m.get("prevention") or m.get("prevent") or linked_spec.get("message")
                or linked_rule.get("title") or m.get("title") or m.get("description") or ""
            )
            norm_m.append({
                "id": mid,
                "mistake_id": mid,
                "stage": m.get("stage") or AGENT_TO_STAGE[agent],
                "evidence": str(m.get("evidence") or linked_spec.get("evidence") or m.get("video_slug") or m.get("video") or "central-kqe"),
                "issue": str(m.get("issue") or m.get("description") or m.get("title") or ""),
                "prevent": str(prevent_val),
                "rule_id": rid,
                "confirmed": True,
                "category": cat,
                "format": fmt,
                "target_agent": agent,
            })
        for r in r_list:
            if not isinstance(r, dict):
                continue
            r_status = r.get("status", "active")
            require(r_status in VALID_STATUSES, f"unknown rule status: {r_status!r}")
            if r_status != "active":
                continue
            agent = _agent_from_record(r)
            enf = r.get("enforce") if "enforce" in r else r.get("enforcement", "reviewer")
            require(enf in ("code", "reviewer"), f"unknown rule enforcement: {enf!r}")
            rid = str(r.get("rule_id") or r.get("id") or "")
            spec = r.get("check") if isinstance(r.get("check"), dict) else {}
            instruction = str(spec.get("message") or r.get("instruction") or r.get("description") or r.get("title") or rid)
            fmt = str(r.get("format") or spec.get("format") or "all").strip().lower()
            require(fmt in (*FORMATS, "all"), f"unknown rule format: {fmt!r}")
            report_check_target = spec.get("report_check") if isinstance(spec.get("report_check"), str) and spec.get("report_check").strip() else rid
            entry = {
                "id": rid,
                "rule_id": rid,
                "mistake_id": str(r.get("mistake_id") or ""),
                "stage": r.get("stage") or AGENT_TO_STAGE[agent],
                "status": "active",
                "instruction": instruction,
                "target_agent": agent,
                "format": fmt,
                "enforcement": enf,
                "check": spec,
                "operator": "report_check" if enf == "code" else None,
                "value": report_check_target if enf == "code" else None,
            }
            if isinstance(r.get("applies_to"), dict):
                entry["applies_to"] = r["applies_to"]
            norm_r.append(entry)
        return norm_m, norm_r
    mistakes, rules = raw_m, raw_r
    by_id = {}
    for m in mistakes:
        require(
            isinstance(m, dict)
            and all(
                text(m.get(k))
                for k in ("id", "evidence", "issue", "prevent", "rule_id")
            )
            and m.get("confirmed") is True
            and m.get("category") in ("production", "analytics")
            and m.get("format") in (*FORMATS, "all")
            and m.get("target_agent") in AGENTS,
            "invalid confirmed mistake record",
        )
        require(m["id"] not in by_id, "duplicate mistake ID")
        by_id[m["id"]] = m
    seen = set()
    for r in rules:
        require(
            isinstance(r, dict)
            and all(
                text(r.get(k))
                for k in ("id", "mistake_id", "instruction", "target_agent", "format")
            ),
            "invalid custom check",
        )
        m = by_id.get(r["mistake_id"])
        require(
            m
            and r["id"] == m["rule_id"]
            and r["id"] not in seen
            and r["instruction"] == m["prevent"]
            and r["target_agent"] == m["target_agent"]
            and r["format"] == m["format"],
            "mismatched or duplicate rule",
        )
        seen.add(r["id"])
        require(r.get("enforcement") in ("reviewer", "code"), "invalid enforcement")
        if r["enforcement"] == "code":
            op = r.get("operator")
            value = r.get("value")
            allowed = (
                op == "title_max"
                and r["target_agent"] == "agent1"
                and type(value) is int
                and 1 <= value <= 100
            ) or (
                op == "report_check"
                and r["target_agent"] != "agent1"
                and text(value)
                and ID.fullmatch(value)
            )
            require(allowed, "unsupported code check")
    require(
        len(seen) == len(mistakes),
        "incomplete mistake/rule pair; reconcile before continuing",
    )
    return mistakes, rules
