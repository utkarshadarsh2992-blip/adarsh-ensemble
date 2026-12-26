"""Release packaging regressions for the complete, bounded source-review index."""
from __future__ import annotations

import importlib.util
import json
import math
import re
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts/build_offline_reference.py"
spec = importlib.util.spec_from_file_location("release_reference_builder", SCRIPT)
builder = importlib.util.module_from_spec(spec)
assert spec and spec.loader
spec.loader.exec_module(builder)


def init_repo(root: Path, content: str):
    subprocess.run(["git", "init", "-q", str(root)], check=True)
    (root / "large_source.py").write_text(content, encoding="utf-8")
    subprocess.run(["git", "-C", str(root), "add", "large_source.py"], check=True)


def test_current_tracked_checkout_builds_complete_review_within_native_budget():
    expected = {p.as_posix() for p in builder._review_candidates(ROOT)}
    index = builder.build_review_index(ROOT)
    assert {row["path"] for row in index["files"]} == expected
    assert {"content_agent.py", "agent_runtime.py", "kqe_runtime.py", "social_accounts.py"} <= expected
    assert index["coverage"]["files"] == len(expected)
    assert index["coverage"]["bytes"] <= builder.MAX_REVIEW_TOTAL_BYTES
    payload = json.dumps(index, ensure_ascii=False, separators=(",", ":")).encode()
    assert len(payload) <= builder.MAX_REVIEW_OUTPUT_BYTES
    engine = (ROOT / "android/app/src/main/java/app/adarsh/ensemble/Engine.kt").read_text()
    expression = re.search(r"private const val MAX_REFERENCE_BYTES = ([^\n]+)", engine).group(1)
    factors = [int(n) for n in re.findall(r"(\d+)L", expression)]
    assert factors and math.prod(factors) == builder.MAX_REVIEW_OUTPUT_BYTES
    assert builder.MAX_TOTAL_BYTES == 4 * 1024 * 1024
    assert builder.MAX_REVIEW_TOTAL_BYTES == 8 * 1024 * 1024


def test_complete_review_preserves_source_larger_than_legacy_budget(tmp_path):
    content = "x" * (builder.MAX_TOTAL_BYTES + 1024) + "\nfull_source_tail\n"
    init_repo(tmp_path, content)
    index = builder.build_review_index(tmp_path)
    assert index["files"] == [{"path": "large_source.py", "content": content}]
    assert index["coverage"]["bytes"] == len(content.encode())
    assert builder.build_index(tmp_path)["files"] == []


def test_cli_full_review_uses_its_own_serialized_budget(tmp_path):
    # JSON escaping makes the serialized index exceed the legacy output budget,
    # even though its source bytes are below the legacy source budget.
    content = "\\" * (builder.MAX_TOTAL_BYTES // 2 + 512 * 1024)
    init_repo(tmp_path, content)
    curated = tmp_path / "curated.json"
    review = tmp_path / "review.json"
    subprocess.run([sys.executable, str(SCRIPT), "--root", str(tmp_path), "--output", str(curated),
                    "--review-output", str(review)], check=True, capture_output=True, text=True)
    assert curated.is_file() and review.is_file()
    assert review.stat().st_size > builder.MAX_TOTAL_BYTES + 512 * 1024
    assert review.stat().st_size <= builder.MAX_REVIEW_OUTPUT_BYTES
    assert json.loads(review.read_text())["files"] == [{"path": "large_source.py", "content": content}]


def test_review_source_limit_still_fails_without_truncating(tmp_path, monkeypatch):
    init_repo(tmp_path, "x" * 65)
    monkeypatch.setattr(builder, "MAX_REVIEW_TOTAL_BYTES", 64)
    with pytest.raises(ValueError, match="no partial index was written"):
        builder.build_review_index(tmp_path)


def test_review_serialized_limit_still_fails_before_writing_full_asset(tmp_path, monkeypatch):
    init_repo(tmp_path, "\\" * 100)
    curated, review = tmp_path / "curated.json", tmp_path / "review.json"
    monkeypatch.setattr(builder, "MAX_REVIEW_OUTPUT_BYTES", 128)
    monkeypatch.setattr(sys, "argv", [str(SCRIPT), "--root", str(tmp_path), "--output", str(curated),
                                     "--review-output", str(review)])
    with pytest.raises(SystemExit, match="Serialized full read-only source review index exceeds"):
        builder.main()
    assert not review.exists()
