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
provider = "gsk_test_123456"
setenv('GROQ_API_KEY', 'arbitrary-fixture-secret')
os.environ["OTHER_API_KEY"] = "another-fixture-secret"
runtime_key = os.getenv("GROQ_API_KEY")
regular = "safe source"
'''
    out = _builder.sanitize_source(sample)
    for value in (
        "TOP_SECRET_SENTINEL", "PW_SENTINEL", "123456", "eyJaaaaaaaa", "gsk_test_123456",
        "arbitrary-fixture-secret", "another-fixture-secret",
    ):
        assert value not in out
    assert "GROQ_API_KEY" in out and "OTHER_API_KEY" in out
    assert 'os.getenv("GROQ_API_KEY")' in out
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


def test_review_index_includes_new_fixed_module_and_architecture_docs_without_untracked_runtime(tmp_path):
    import subprocess
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    (tmp_path / "source_review.py").write_text('print("source review implementation")\n')
    (tmp_path / "untracked_runtime.py").write_text('print("never package arbitrary runtime")\n')
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs/QWEN_PRIMARY.md").write_text("Source review boundary and coverage")
    (tmp_path / "config.py").write_text('api_key = "TOP_PRIVATE_SENTINEL"\nroute = "safe"\n')
    subprocess.run(["git", "-C", str(tmp_path), "add", "config.py"], check=True)
    index = _builder.build_review_index(tmp_path)
    rows = {row["path"]: row["content"] for row in index["files"]}
    assert "source_review.py" in rows
    assert "docs/QWEN_PRIMARY.md" in rows
    assert "untracked_runtime.py" not in rows
    assert "config.py" in rows and "TOP_PRIVATE_SENTINEL" not in rows["config.py"]
    assert index["reviewIndex"] is True


def test_gradle_snapshot_inputs_do_not_exclude_reviewable_implementation_or_tests():
    gradle = (ROOT / "android/app/build.gradle.kts").read_text()
    section = gradle.split('val syncAppReference =', 1)[1].split('tasks.named("preBuild")', 1)[0]
    assert 'include("**/*.py"' in section
    assert '"**/*.kt"' in section
    assert 'docs/QWEN_PRIMARY.md' in section
    assert 'exclude("**/SecureKeys.kt"' not in section
    assert '"**/tests/**"' not in section


def test_cli_writes_curated_output_and_optional_full_review_output(tmp_path):
    import subprocess

    (tmp_path / "ui/src/js").mkdir(parents=True)
    (tmp_path / "ui/src/js/chat.js").write_text("const safe = 'curated path';", encoding="utf-8")
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests/test_review.py").write_text("setenv('GROQ_API_KEY', 'cli-fixture-secret')", encoding="utf-8")
    curated_path = tmp_path / "offline-app-reference.json"
    review_path = tmp_path / "app-source-review-reference.json"

    subprocess.run([
        "python3", str(SCRIPT), "--root", str(tmp_path), "--output", str(curated_path),
        "--review-output", str(review_path),
    ], check=True, capture_output=True, text=True)

    curated = json.loads(curated_path.read_text(encoding="utf-8"))
    review = json.loads(review_path.read_text(encoding="utf-8"))
    curated_paths = {row["path"] for row in curated["files"]}
    review_rows = {row["path"]: row["content"] for row in review["files"]}
    assert "ui/src/js/chat.js" in curated_paths
    assert "tests/test_review.py" not in curated_paths
    assert "tests/test_review.py" in review_rows
    assert "cli-fixture-secret" not in review_rows["tests/test_review.py"]
    assert review["reviewIndex"] is True
    assert curated.get("reviewIndex") is not True


def test_gradle_and_engine_use_separate_review_asset_without_changing_curated_loader():
    gradle = (ROOT / "android/app/build.gradle.kts").read_text()
    engine = (ROOT / "android/app/src/main/java/app/adarsh/ensemble/Engine.kt").read_text()
    open_models = (ROOT / "android/app/src/main/java/app/adarsh/ensemble/OpenModels.kt").read_text()
    section = gradle.split('val syncAppReference =', 1)[1].split('tasks.named("preBuild")', 1)[0]
    assert 'val reviewReferenceAsset = File(referenceDir.get().asFile, "app-source-review-reference.json")' in gradle
    assert 'outputs.file(referenceAsset)' in section and 'outputs.file(reviewReferenceAsset)' in section
    assert '"--review-output", reviewReferenceAsset.absolutePath' in section
    assert 'private const val REFERENCE_ASSET = "app-source-review-reference.json"' in engine
    assert 'private const val REFERENCE_ASSET = "offline-app-reference.json"' in open_models
