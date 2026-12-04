from __future__ import annotations

import importlib.util
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts/build_offline_reference.py"
_spec = importlib.util.spec_from_file_location("offline_reference_builder", SCRIPT)
_builder = importlib.util.module_from_spec(_spec)
assert _spec and _spec.loader
_spec.loader.exec_module(_builder)


def test_index_reads_only_fixed_allowlisted_paths_and_excludes_private_stores(tmp_path):
    (tmp_path / "ui/src/js").mkdir(parents=True)
    (tmp_path / "ui/src/js/chat.js").write_text("const safe = 'chat routing';", encoding="utf-8")
    (tmp_path / "ui/src/js/private.json").write_text('{"secret":"JSON_PRIVATE_SENTINEL"}', encoding="utf-8")
    (tmp_path / "private-target.txt").write_text("SYMLINK_PRIVATE_SENTINEL", encoding="utf-8")
    (tmp_path / "ui/src/js/linked.js").symlink_to(tmp_path / "private-target.txt")
    (tmp_path / "android/app/src/main/java/app/adarsh/ensemble").mkdir(parents=True)
    (tmp_path / "android/app/src/main/java/app/adarsh/ensemble/SecureKeys.kt").write_text("STORE_PRIVATE_SENTINEL", encoding="utf-8")
    (tmp_path / "android/app/src/main/java/app/adarsh/ensemble/MainActivity.kt").write_text("class MainActivity", encoding="utf-8")
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests/private.py").write_text("TEST_PRIVATE_SENTINEL", encoding="utf-8")
    (tmp_path / "config.py").write_text("CONFIG_PRIVATE_SENTINEL", encoding="utf-8")
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs/OFFLINE_SOURCE_ACCESS.md").write_text("read-only source boundary", encoding="utf-8")

    index = _builder.build_index(tmp_path)
    paths = {row["path"] for row in index["files"]}
    dumped = json.dumps(index)
    assert "ui/src/js/chat.js" in paths
    assert "android/app/src/main/java/app/adarsh/ensemble/MainActivity.kt" in paths
    assert "docs/OFFLINE_SOURCE_ACCESS.md" in paths
    assert not any("SecureKeys" in path for path in paths)
    assert "ui/src/js/private.json" not in paths
    assert "ui/src/js/linked.js" not in paths
    assert "tests/private.py" not in paths
    assert "config.py" not in paths
    for sentinel in ("JSON_PRIVATE_SENTINEL", "SYMLINK_PRIVATE_SENTINEL", "STORE_PRIVATE_SENTINEL", "TEST_PRIVATE_SENTINEL", "CONFIG_PRIVATE_SENTINEL"):
        assert sentinel not in dumped


def test_credential_literals_and_common_token_shapes_are_redacted():
    sample = '''
API_KEY = "TOP_SECRET_SENTINEL"
"password": "PW_SENTINEL"
pin: 123456
bearer = "eyJaaaaaaaaaaaaaaaa.eyJbbbbbbbbbbbbbbbb.eyJcccccccccccccccc"
provider = "gsk_abcdefghijklmnopqrstuvwx"
regular = "safe source"
'''
    out = _builder.sanitize_source(sample)
    for value in ("TOP_SECRET_SENTINEL", "PW_SENTINEL", "123456", "eyJaaaaaaaa", "gsk_abcdefghijkl"):
        assert value not in out
    assert "[REDACTED]" in out
    assert 'regular = "safe source"' in out


def test_packaged_index_has_a_fixed_small_file_and_total_budget(tmp_path):
    (tmp_path / "ui/src/js").mkdir(parents=True)
    (tmp_path / "ui/src/js/chat.js").write_text("x" * (_builder.MAX_FILE_BYTES + 1), encoding="utf-8")
    (tmp_path / "ui/src/js/other.js").write_text("allowed", encoding="utf-8")
    index = _builder.build_index(tmp_path)
    assert all(len(row["content"].encode("utf-8")) <= _builder.MAX_FILE_BYTES for row in index["files"])
    assert len(index["files"]) <= _builder.MAX_FILES
    assert index["readOnly"] is True
