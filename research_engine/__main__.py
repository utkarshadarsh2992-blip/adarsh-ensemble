"""CLI:  python -m research_engine ask "question" [--depth quick|standard|deep|academic] [--out report.md]
       python -m research_engine selfcheck        (offline: reports which optional capabilities are installed)
       python -m research_engine sessions
The engine is used from the CLI regardless of RESEARCH_ENGINE (that flag only gates the ADARSH integration points)."""
from __future__ import annotations

import argparse
import asyncio
import importlib.util
import sys

from .config import ResearchConfig


def selfcheck() -> int:
    from .security import classify_ip
    from .memory import ResearchMemory
    ok = True
    checks = [("loopback blocked", classify_ip("127.0.0.1") is not None), ("metadata ip blocked", classify_ip("169.254.169.254") is not None),
              ("public ip allowed", classify_ip("8.8.8.8") is None)]
    try:
        ResearchMemory("").list_sessions()
        checks.append(("sqlite memory", True))
    except Exception:
        checks.append(("sqlite memory", False))
    for name, good in checks:
        print(("PASS " if good else "FAIL ") + name)
        ok &= good
    for mod, what in (("starlette", "HTTP API"), ("trafilatura", "better text extraction"), ("playwright", "JavaScript pages (also needs `playwright install chromium`)"),
                      ("yt_dlp", "YouTube search/subtitles"), ("youtube_transcript_api", "YouTube transcripts")):
        print(f"{'found  ' if importlib.util.find_spec(mod) else 'missing'} optional {mod}: {what}")
    return 0 if ok else 1


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="research_engine")
    sub = ap.add_subparsers(dest="cmd", required=True)
    a = sub.add_parser("ask")
    a.add_argument("question")
    a.add_argument("--depth", default="standard", choices=["quick", "standard", "deep", "academic"])
    a.add_argument("--out", default="")
    sub.add_parser("selfcheck")
    sub.add_parser("sessions")
    args = ap.parse_args(argv)
    if args.cmd == "selfcheck":
        return selfcheck()
    cfg = ResearchConfig.from_env()
    if args.cmd == "sessions":
        from .memory import ResearchMemory
        for s in ResearchMemory(cfg.db_path).list_sessions(50):
            print(s["id"], s["created_at"], s["question"][:80])
        return 0
    from .engine import ResearchEngine
    eng = ResearchEngine(cfg)
    rep = asyncio.run(eng.run(args.question, args.depth, progress=lambda e: print(f"[{e.stage}] {e.message}", file=sys.stderr)))
    if args.out:
        with open(args.out, "w", encoding="utf-8") as fh:
            fh.write(rep.markdown)
        print(f"report written to {args.out}", file=sys.stderr)
    else:
        print(rep.markdown)
    return 0


if __name__ == "__main__":
    sys.exit(main())
