"""Validate existing blind payload and independent review without rewriting files."""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import sys
from urllib.parse import urlsplit

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from kqe_paths import digest, load, row, url_rows, url_shape_rows
from factcheck.extract_blind_claims import extract

REPORT_KEYS = {"claim_id", "verdict", "evidence_urls", "correction_suggestion", "note"}
VERDICTS = {"VERIFIED", "NEEDS_FIX", "UNVERIFIED"}


def compute_blind_payload_digest(blind_path: Path) -> str:
    return hashlib.sha256(Path(blind_path).read_bytes()).hexdigest()


def check(root: Path, check_urls: bool = True) -> list[dict]:
    """Fail closed on missing, changed, stale or malformed review inputs."""
    folder = Path(root) / "02_script"
    rows = []
    blind_path = folder / "claims_blind.json"
    try:
        expected = extract(Path(root))
        blind = load(blind_path)
        if blind != expected:
            raise ValueError("blind payload differs from exact sanitized script/research claims")
        blind_file_sha = hashlib.sha256(blind_path.read_bytes()).hexdigest()
        blind_canon_sha = digest(blind)
        rows.append(row("FACT_BLIND_PAYLOAD", True, "exact match", "exact sanitized payload"))
    except (OSError, ValueError, TypeError, KeyError) as exc:
        return [row("FACT_BLIND_PAYLOAD", False, str(exc), "existing exact sanitized payload")]
    report_path = folder / "factcheck_report.json"
    try:
        report = load(report_path)
        if (not isinstance(report, dict)
                or "claims" not in report
                or "blind_payload_digest" not in report
                or set(report) != {"claims", "blind_payload_digest"}
                or not isinstance(report["claims"], list)):
            raise ValueError("report must contain exactly claims and mandatory blind_payload_digest")
        reported_digest = report["blind_payload_digest"]
        digest_ok = (isinstance(reported_digest, str)
                     and reported_digest in {blind_file_sha, blind_canon_sha})
        rows.append(row(
            "FACT_BLIND_DIGEST", digest_ok, reported_digest, blind_file_sha,
            "Re-run blind fact-check when claims_blind.json SHA-256 changes.",
        ))
        expected_ids = {item["claim_id"] for item in expected["claims"]}
        seen = set()
        for item in report["claims"]:
            if not isinstance(item, dict) or set(item) != REPORT_KEYS:
                raise ValueError("each review must contain exactly the five required fields")
            cid = item["claim_id"]
            if not isinstance(cid, str) or cid not in expected_ids or cid in seen:
                raise ValueError("unknown or duplicate claim_id in review")
            seen.add(cid)
            if not isinstance(item["verdict"], str) or item["verdict"] not in VERDICTS:
                raise ValueError("invalid verdict")
            if not all(isinstance(item[key], str) for key in ("note", "correction_suggestion")):
                raise ValueError("note and correction_suggestion must be strings")
            urls = item["evidence_urls"]
            if not isinstance(urls, list) or not all(isinstance(url, str) for url in urls):
                raise ValueError("evidence_urls must be a list of HTTP(S) URL strings")
            if item["verdict"] == "VERIFIED" and not urls:
                raise ValueError("VERIFIED review needs a nonempty evidence_urls list")
            if len(set(urls)) != len(urls):
                raise ValueError("duplicate evidence URL in a claim")
            for url in urls:
                parsed = urlsplit(url)
                if (parsed.scheme not in {"http", "https"} or not parsed.hostname
                        or parsed.username is not None or parsed.password is not None
                        or any(character.isspace() for character in url)):
                    raise ValueError("evidence URLs must be absolute HTTP(S) URLs without credentials")
                _ = parsed.port  # Reject malformed port numbers as well.
        if seen != expected_ids:
            raise ValueError("report must cover every claim exactly once")
        # Freshness is cryptographically enforced by FACT_BLIND_DIGEST (st_mtime_ns is not authoritative).
        rows.append(row("FACT_REPORT_SCHEMA", True, len(seen), len(expected_ids)))
    except (OSError, ValueError, TypeError, KeyError) as exc:
        rows.append(row("FACT_REPORT_SCHEMA", False, str(exc), "complete exact review schema"))
        return rows
    for item in report["claims"]:
        cid = item["claim_id"]
        rows.append(row(f"FACT_VERDICT_{cid}", item["verdict"] == "VERIFIED",
                        item["verdict"], "VERIFIED", item["note"], kind="blind_review"))
        try:
            if check_urls:
                rows.extend(url_rows(item["evidence_urls"], f"FACT_EVIDENCE_{cid}"))
            else:
                rows.extend(url_shape_rows(item["evidence_urls"], f"FACT_EVIDENCE_{cid}"))
        except (OSError, ValueError, TypeError) as exc:
            rows.append(row(f"FACT_EVIDENCE_{cid}", False, str(exc), "reachable HTTP(S) evidence"))
    return rows


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--video-dir", required=True, type=Path)
    parser.add_argument("--skip-http", action="store_true")
    args = parser.parse_args(argv)
    rows = check(args.video_dir, check_urls=not args.skip_http)
    print(json.dumps(rows, ensure_ascii=False, indent=2))
    return 0 if all(item["passed"] for item in rows) else 1


if __name__ == "__main__":
    raise SystemExit(main())
